"""Strict live-map identification from entity world coordinates.

The legacy :meth:`MapService.identify_map` (left untouched) only checks whether
*any* profile byte of a cell column is within tolerance of a point's Y, so a
map can "match" points standing at a different X inside the same cell column,
and flying entities hovering a little above a platform can make a different
map score higher than the map the player is actually standing on.

This module scores the raw map cells at the **exact** pixel column of each
point (``profile[x - col*32]``) using the same cell layout as the GhostCore
MapData loader:

* terrain cells (type 1/2 and other profile terrains such as 7): surface is
  ``row*32 + profile[offset]`` when ``profile[offset] <= 32``;
* type 5/6 thin platforms: surface is the horizontal line ``row*32 + 1``;
* type 0/255 (empty) and type 4 (rope/vine rails) are not terrain.

Rows ``row-1 .. row+1`` are inspected because a surface at the bottom of a cell
(or a point standing 1-2 px above it) can fall on the adjacent row boundary.
The confidence rule (hits ratio + runner-up margin) follows the legacy
identifier so callers get ``None`` instead of a guess when the evidence is
ambiguous.
"""
from __future__ import annotations

import struct
from typing import Any, Iterable, Optional

CELL_SIZE = 32
CELL_BYTES = 36
PROFILE_LEN = 32
EMPTY_TYPES = (0, 255, 4)   # empty cells and rope/vine rails (not standable)
THIN_TYPES = (5, 6)         # horizontal one-way thin platforms at row*32 + 1


def _exact_surface_hits(raw: bytes, w: int, h: int,
                        pts: list[tuple[float, float]], tolerance: float) -> int:
    cells = w * h
    hits = 0
    for x, y in pts:
        if x < 0 or y < 0 or x >= w * CELL_SIZE or y >= h * CELL_SIZE + CELL_SIZE:
            continue
        col = int(x // CELL_SIZE)
        row = int(y // CELL_SIZE)
        off = int(x - col * CELL_SIZE)
        if off < 0:
            off = 0
        elif off > 31:
            off = 31
        found = False
        for layer in range(2):
            base = 8 + layer * cells * CELL_BYTES
            for r0 in (row - 1, row, row + 1):
                if r0 < 0 or r0 >= h:
                    continue
                o = base + (col * h + r0) * CELL_BYTES
                t = raw[o + 2]
                if t in EMPTY_TYPES:
                    continue
                if t in THIN_TYPES:
                    if abs(r0 * CELL_SIZE + 1 - y) <= tolerance:
                        found = True
                        break
                    continue
                b = raw[o + 3 + off]
                if b <= PROFILE_LEN and abs(r0 * CELL_SIZE + b - y) <= tolerance:
                    found = True
                    break
            if found:
                break
        if found:
            hits += 1
    return hits


def identify_map_strict(points: Iterable[tuple[float, float]],
                        map_files: Iterable[tuple[str, Any]],
                        tolerance: float = 4.0, min_ratio: float = 0.6,
                        min_points: int = 6, margin: float = 1.25,
                        logger=None) -> Optional[dict[str, Any]]:
    """Return the unique map matching ``points`` at their exact pixel column."""
    pts = [(float(x), float(y)) for x, y in points
           if x is not None and y is not None]
    if len(pts) < min_points:
        return None
    max_x = max(x for x, _ in pts)
    max_y = max(y for _, y in pts)
    scored: list[tuple[int, str, str, int, int]] = []
    for key, path in map_files:
        try:
            with open(path, "rb") as fh:
                hdr = fh.read(8)
                if len(hdr) < 8:
                    continue
                w, h = struct.unpack_from("<II", hdr, 0)
                if w <= 0 or h <= 0 or w > 4096 or h > 4096:
                    continue
                if w * CELL_SIZE < max_x + 8 or h * CELL_SIZE < max_y + 8:
                    continue
                rest = fh.read()
        except OSError:
            continue
        raw = hdr + rest
        if len(raw) < 8 + w * h * CELL_BYTES * 2:
            continue
        hits = _exact_surface_hits(raw, w, h, pts, tolerance)
        if hits > 0:
            scored.append((hits, key, str(path), w, h))
    if not scored:
        return None
    scored.sort(key=lambda t: (-t[0], t[1]))
    best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    need = max(min_points, int(len(pts) * min_ratio + 0.999))
    if best[0] < need:
        return None
    if second > 0 and second * margin > best[0]:
        return None
    return {
        "key": best[1], "hits": best[0], "total": len(pts), "second": second,
        "width": best[3], "height": best[4], "source": best[2],
    }
