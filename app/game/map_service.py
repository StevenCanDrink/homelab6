"""Map service: locate/decode Ghost Online .map files, cache decoded maps and PNG
previews, and accept map binary data from the GoC protocol decoder (type 97)."""
from __future__ import annotations

import logging
import os
import re
import struct
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from .map_decoder import DecodedMap, MapFormatError, decode_map_binary, render_map_png

log = logging.getLogger("goc.maps")

DEFAULT_GAME_MAP_DIRS = [
    Path(r"C:\VTCZone\Games\Ghost_Online_PC_VTC\data\Map"),
    Path(r"C:\VTCZone\Games\Ghost_Online_PC_VTC\data\map"),
    Path(r"C:\Mgame\Common\Map"),
]


class MapService:
    def __init__(self, root: Path, bus=None, map_dir: str | Path | None = None,
                 logger: logging.Logger | None = None) -> None:
        self.root = Path(root)
        self.bus = bus
        self.log = logger or log
        self.lock = threading.RLock()
        self._cache: dict[str, DecodedMap] = {}
        self._png_cache: dict[str, bytes] = {}
        self._ingested: dict[str, tuple[bytes, str]] = {}
        self._snapshot_cache: dict[str, dict[str, Any]] = {}
        self._files_cache: Optional[list[tuple[str, Path]]] = None
        dirs: list[Path] = []
        if map_dir:
            dirs.append(Path(map_dir))
        env = os.environ.get("GOC_MAP_DIR")
        if env:
            dirs.extend(Path(p) for p in env.split(os.pathsep) if p)
        dirs.append(self.root / "maps")
        dirs.append(self.root / "data" / "Map")
        dirs.extend(DEFAULT_GAME_MAP_DIRS)
        seen: set[str] = set()
        self.map_dirs: list[Path] = []
        for d in dirs:
            try:
                rp = d.expanduser().resolve()
            except OSError:
                rp = d
            key = str(rp).lower()
            if key not in seen and rp.is_dir():
                seen.add(key)
                self.map_dirs.append(rp)

    # -- discovery --------------------------------------------------------
    def list_maps(self) -> list[str]:
        names: set[str] = set(self._ingested.keys())
        for d in self.map_dirs:
            try:
                for p in d.glob("*.map"):
                    names.add(p.stem)
            except OSError:
                continue
        return sorted(names)

    def resolve_file(self, key: str) -> Optional[Path]:
        safe = re.sub(r"[^A-Za-z0-9_\-]", "", str(key))
        if not safe:
            return None
        for d in self.map_dirs:
            p = d / f"{safe}.map"
            if p.is_file():
                return p
        # case-insensitive fallback
        low = safe.lower()
        for d in self.map_dirs:
            try:
                for p in d.glob("*.map"):
                    if p.stem.lower() == low:
                        return p
            except OSError:
                continue
        return None

    def info(self) -> dict[str, Any]:
        maps = self.list_maps()
        return {
            "map_dirs": [str(d) for d in self.map_dirs],
            "maps": maps,
            "count": len(maps),
        }

    def _map_files(self) -> list[tuple[str, Path]]:
        """Cached (stem, path) list across all map dirs (first dir wins)."""
        with self.lock:
            if self._files_cache is not None:
                return self._files_cache
        found: dict[str, tuple[str, Path]] = {}
        for d in self.map_dirs:
            try:
                for p in d.glob("*.map"):
                    key = p.stem.lower()
                    if key not in found:
                        found[key] = (p.stem, p)
            except OSError:
                continue
        out = sorted(found.values(), key=lambda t: t[0].lower())
        with self.lock:
            self._files_cache = out
        return out

    @staticmethod
    def _surface_hits(raw: bytes, w: int, h: int, pts: list[tuple[float, float]],
                      tolerance: float) -> int:
        cells = w * h
        hits = 0
        for x, y in pts:
            if x < 0 or y < 0 or x >= w * 32 or y >= h * 32 + 32:
                continue
            col = int(x // 32)
            row = int(y // 32)
            found = False
            for layer in range(2):
                base = 8 + layer * cells * 36
                for r0 in (row - 1, row, row + 1):
                    if r0 < 0 or r0 >= h:
                        continue
                    o = base + (col * h + r0) * 36
                    if raw[o + 2] not in (1, 2):
                        continue
                    prof = raw[o + 3:o + 35]
                    for b in prof:
                        if b <= 32 and abs(r0 * 32 + b - y) <= tolerance:
                            found = True
                            break
                    if found:
                        break
                if found:
                    break
            if found:
                hits += 1
        return hits

    def identify_map(self, points: list[tuple[float, float]], tolerance: float = 6.0,
                     min_ratio: float = 0.6, min_points: int = 6) -> Optional[dict[str, Any]]:
        """Identify the current map from live entity/player world coordinates.

        Every point is checked against the terrain surface of each map binary.
        Returns ``{"key", "hits", "total", "second", "width", "height", "source"}``
        when a unique match is found, otherwise ``None``.
        """
        pts = [(float(x), float(y)) for x, y in points
               if x is not None and y is not None]
        if len(pts) < min_points:
            return None
        max_x = max(x for x, _ in pts)
        max_y = max(y for _, y in pts)
        scored: list[tuple[int, str, str, int, int]] = []
        for key, path in self._map_files():
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            if len(raw) < 8:
                continue
            w, h = struct.unpack_from("<II", raw, 0)
            if w <= 0 or h <= 0 or w > 4096 or h > 4096:
                continue
            if len(raw) < 8 + w * h * 72:
                continue
            if w * 32 < max_x + 8 or h * 32 < max_y + 8:
                continue
            hits = self._surface_hits(raw, w, h, pts, tolerance)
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
        if second > 0 and second * 1.25 > best[0]:
            return None
        return {
            "key": best[1], "hits": best[0], "total": len(pts), "second": second,
            "width": best[3], "height": best[4], "source": best[2],
        }

    # -- decode / ingest --------------------------------------------------
    def ingest_binary(self, key: str, data: bytes, source: str = "goc") -> DecodedMap:
        raw = bytes(data)
        key = str(key).strip()
        # validate before replacing any previously ingested map
        decoded = decode_map_binary(raw, key=key, source=source)
        with self.lock:
            self._ingested[key] = (raw, source)
            self._cache[key] = decoded
            self._png_cache.pop(key, None)
            self._snapshot_cache.pop(key, None)
        self.log.info("[Map] Decoded map %s from %s (%dx%d cells, %d platforms, %d markers)",
                      key, source, decoded.width, decoded.height,
                      len(decoded.platforms), len(decoded.markers))
        self._publish(key, decoded)
        return decoded

    def load(self, key: str, force: bool = False) -> Optional[DecodedMap]:
        if not key:
            return None
        with self.lock:
            if not force and key in self._cache:
                return self._cache[key]
            if key in self._ingested:
                data, source = self._ingested[key]
                try:
                    decoded = decode_map_binary(data, key=key, source=source)
                except MapFormatError as exc:
                    self.log.warning("[Map] Failed to decode ingested map %s: %s", key, exc)
                    return None
                self._cache[key] = decoded
                self._png_cache.pop(key, None)
                self._snapshot_cache.pop(key, None)
                self.log.info("[Map] Decoded map %s from %s (%dx%d cells, %d platforms, %d markers)",
                              key, source, decoded.width, decoded.height,
                              len(decoded.platforms), len(decoded.markers))
                self._publish(key, decoded)
                return decoded
            path = self.resolve_file(key)
            if path is None:
                return None
            try:
                raw = path.read_bytes()
                decoded = decode_map_binary(raw, key=key, source=str(path))
            except (OSError, MapFormatError) as exc:
                self.log.warning("[Map] Failed to load %s: %s", key, exc)
                return None
            self._cache[key] = decoded
            self._snapshot_cache.pop(key, None)
            self.log.info("[Map] Loaded map %s (%dx%d cells, %d platforms, %d markers) from %s",
                          key, decoded.width, decoded.height,
                          len(decoded.platforms), len(decoded.markers), path)
            self._publish(key, decoded)
            return decoded

    def _publish(self, key: str, decoded: DecodedMap) -> None:
        if self.bus is not None:
            self.bus.publish("map_loaded", {"key": key, "width": decoded.width,
                                            "height": decoded.height,
                                            "platforms": len(decoded.platforms)})

    def metadata(self, key: str) -> Optional[dict[str, Any]]:
        decoded = self.load(key)
        if decoded is None:
            return None
        meta = decoded.metadata()
        qkey = urllib.parse.quote(key, safe="")
        meta["image_url"] = f"/api/map/{qkey}/image"
        return meta

    def image_png(self, key: str) -> Optional[bytes]:
        with self.lock:
            if key in self._png_cache:
                return self._png_cache[key]
        decoded = self.load(key)
        if decoded is None:
            return None
        try:
            png = render_map_png(decoded)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[Map] render failed for %s: %s", key, exc)
            return None
        with self.lock:
            self._png_cache[key] = png
        return png

    def map_data_for_pathfinder(self, key: str):
        """Build a pathfinder.MapData using platforms derived from the map."""
        from .pathfinder import MapData, PlatformNode
        decoded = self.load(key)
        if decoded is None:
            return None
        platforms = [
            PlatformNode(id=p.id, x1=p.x1, x2=p.x2, y=p.y, attrs=p.layer)
            for p in decoded.platforms
        ]
        return MapData(
            key=key,
            width=int(decoded.world_width),
            height=int(decoded.world_height),
            platforms=platforms,
            edges=[],
            tile_size=int(decoded.cell_size),
            warp_gate_areas=[],
        )

    def snapshot_for(self, key: str) -> dict[str, Any]:
        if not key:
            return {"key": "", "available": False}
        with self.lock:
            cached = self._snapshot_cache.get(key)
        if cached is not None:
            return dict(cached)
        with self.lock:
            decoded = self._cache.get(key)
            ingested = key in self._ingested
        path: Optional[Path] = None
        if decoded is None:
            decoded = self.load(key)
        if decoded is not None:
            if ingested:
                path = None
            elif decoded.source:
                try:
                    cand = Path(decoded.source)
                    path = cand if cand.is_file() else None
                except OSError:
                    path = None
        if decoded is None:
            snap = {
                "key": key,
                "available": False,
                "maps_known": len(self.list_maps()),
                "hint": "Không tìm thấy file .map cho map này (đặt GOC_MAP_DIR hoặc thư mục maps/)",
            }
        else:
            qkey = urllib.parse.quote(key, safe="")
            snap = {
                "key": key,
                "available": True,
                "width": decoded.width,
                "height": decoded.height,
                "cell_size": decoded.cell_size,
                "world_width": decoded.world_width,
                "world_height": decoded.world_height,
                "platform_count": len(decoded.platforms),
                "marker_count": len(decoded.markers),
                "source": decoded.source,
                "ingested": ingested,
                "file": str(path) if path else None,
                "image_url": f"/api/map/{qkey}/image",
            }
        with self.lock:
            self._snapshot_cache[key] = snap
        return dict(snap)
