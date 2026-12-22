"""Decoder for Ghost Online / GoC map binary data.

Reverse-engineered from ``go_client.exe`` RVA 0xA9F70 (gzip inflate + map bake)
and ``GhostCore.dll`` ``ProtocolHandler::DecodeMapBinaryData`` (RVA 0x604B0).

Map binary layout (after optional gzip decompression)::

    u32 width
    u32 height
    layer0[width * height]   (cell 36 bytes, column-major: index = x * height + y)
    layer1[width * height]

Each 36-byte cell::

    u16 tile_id
    u8  type          0/255 = empty, 1/2 = terrain, 4/5/6/7 = markers/objects
    u8  profile[32]   per-pixel surface height inside the 32-unit cell
                      (<= 32: height offset, 255 / >32: gap)

World coordinates: cell size is 32.0 world units (xmm8 = 32.0 in 0xA9F70),
which matches the game client's map coordinates (e.g. waypoint x/y in patrol
files, player/monster x/y from GameState).
"""
from __future__ import annotations

import gzip
import io
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

CELL_SIZE = 32.0
CELL_BYTES = 36
PROFILE_LEN = 32

# Terrain cell types seen in the live game .map files.
TERRAIN_TYPES = {1, 2}
MARKER_TYPES = {4, 5, 6, 7}

# Palette used for the generated background PNG.  Mirrors the colours used by
# GoC's CPU rasterizer (MapRTT bake): 1 green, 2 orange, 4 yellow, 5/6 magenta,
# others grey on a dark background.
PALETTE: dict[tuple[int, int], tuple[int, int, int, int]] = {
    (0, 1): (0, 165, 110, 255),
    (0, 2): (205, 135, 70, 255),
    (1, 1): (0, 200, 135, 255),
    (1, 2): (175, 115, 65, 255),
    (0, 4): (255, 220, 0, 255),
    (1, 4): (255, 220, 0, 255),
    (0, 5): (255, 0, 255, 255),
    (1, 5): (255, 0, 255, 255),
    (0, 6): (255, 0, 255, 255),
    (1, 6): (255, 0, 255, 255),
    (0, 7): (170, 170, 170, 255),
    (1, 7): (170, 170, 170, 255),
}
BACKGROUND = (14, 18, 26, 255)


class MapFormatError(ValueError):
    pass


@dataclass
class MapPlatform:
    id: int
    x1: float
    x2: float
    y: float
    layer: int
    row: int

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x1": self.x1, "x2": self.x2, "y": round(self.y, 2),
                "layer": self.layer, "row": self.row}


@dataclass
class MapMarker:
    type: int
    layer: int
    x: float
    y: float
    value: int           # u16 tile_id / marker value
    col: int
    row: int

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.type, "layer": self.layer, "x": self.x, "y": self.y,
                "value": self.value, "col": self.col, "row": self.row}


@dataclass
class DecodedMap:
    key: str
    width: int
    height: int
    layer_types: list[bytes]         # 2 layers, each width*height bytes (index = x*height + y)
    layer_profiles: list[bytes]      # 2 layers, each width*height*32 bytes
    platforms: list[MapPlatform] = field(default_factory=list)
    markers: list[MapMarker] = field(default_factory=list)
    source: str = ""
    cell_size: float = CELL_SIZE

    @property
    def world_width(self) -> float:
        return self.width * self.cell_size

    @property
    def world_height(self) -> float:
        return self.height * self.cell_size

    def type_at(self, layer: int, col: int, row: int) -> int:
        if not (0 <= layer < 2 and 0 <= col < self.width and 0 <= row < self.height):
            return 0
        return self.layer_types[layer][col * self.height + row]

    def profile_at(self, layer: int, col: int, row: int) -> bytes:
        idx = (col * self.height + row) * PROFILE_LEN
        return self.layer_profiles[layer][idx:idx + PROFILE_LEN]

    def metadata(self) -> dict[str, Any]:
        counts = [0, 0]
        for li in range(2):
            counts[li] = sum(1 for t in self.layer_types[li] if t not in (0, 255))
        return {
            "key": self.key,
            "width": self.width,
            "height": self.height,
            "cell_size": self.cell_size,
            "world_width": self.world_width,
            "world_height": self.world_height,
            "source": self.source,
            "platforms": [p.as_dict() for p in self.platforms],
            "markers": [m.as_dict() for m in self.markers[:200]],
            "marker_count": len(self.markers),
            "nonempty_cells": counts,
        }


# ---------------------------------------------------------------------------
# Payload helpers
# ---------------------------------------------------------------------------

def maybe_decompress(data: bytes) -> bytes:
    """Inflate gzip or zlib payloads (GoC map binary is gzip-compressed)."""
    if data[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(data)
        except OSError as exc:
            raise MapFormatError(f"gzip decode failed: {exc}") from exc
    if len(data) >= 2 and data[0] == 0x78 and data[1] in (0x01, 0x5E, 0x9C, 0xDA):
        try:
            return zlib.decompress(data)
        except zlib.error:
            pass
    return data


def parse_goc_map_envelope(payload: bytes) -> tuple[str, bytes]:
    """Decode GhostCore::ProtocolHandler::DecodeMapBinaryData payload layout.

    ``[u8 type][u16 keyLen][key][u32 dataLen][data]`` (little-endian) — payload is
    the logical message body after the 1-byte GoC message type.
    """
    if len(payload) < 7:
        raise MapFormatError("map envelope too short")
    key_len = struct.unpack_from("<H", payload, 1)[0]
    if 3 + key_len + 4 > len(payload):
        raise MapFormatError("map envelope key out of range")
    key = payload[3:3 + key_len].decode("utf-8", errors="replace")
    off = 3 + key_len
    data_len = struct.unpack_from("<I", payload, off)[0]
    if off + 4 + data_len > len(payload):
        raise MapFormatError("map envelope data out of range")
    return key, payload[off + 4:off + 4 + data_len]


def parse_go_frame_map_binary(frame: bytes) -> tuple[str, bytes]:
    """Decode GoC logical frame type 97 (MapBinaryData).

    ``frame[0]`` is the message type byte; the rest matches DecodeMapBinaryData.
    """
    if len(frame) < 8:
        raise MapFormatError("MapBinaryData frame too short")
    key_len = struct.unpack_from("<H", frame, 1)[0]   # bytes [1..2]
    key_end = 3 + key_len
    if key_end + 4 > len(frame):
        raise MapFormatError("MapBinaryData key out of range")
    key = frame[3:key_end].decode("utf-8", errors="replace")
    data_len = struct.unpack_from("<I", frame, key_end)[0]
    if key_end + 4 + data_len > len(frame):
        raise MapFormatError("MapBinaryData payload out of range")
    return key, frame[key_end + 4:key_end + 4 + data_len]


# ---------------------------------------------------------------------------
# Map binary decoding
# ---------------------------------------------------------------------------

def decode_map_binary(data: bytes, key: str = "map", source: str = "") -> DecodedMap:
    """Decode raw / gzip map binary into :class:`DecodedMap`.

    Data may be the raw ``.map`` file content, gzip-compressed map binary, or a
    GoC map envelope (``parse_goc_map_envelope``) — the format is auto-detected.
    """
    if len(data) < 8:
        raise MapFormatError("map binary too short")
    # auto-detect GoC envelope: raw map first bytes are width/height; envelope
    # has dataLen at [3+keyLen] matching remaining size.
    try:
        env_key, env_data = parse_goc_map_envelope(data)
        raw = maybe_decompress(env_data)
        if _looks_like_map(raw):
            return decode_map_binary(raw, key=env_key or key, source=source)
    except MapFormatError:
        pass

    raw = maybe_decompress(data)
    if len(raw) < 8:
        raise MapFormatError("decompressed map binary too short")
    width, height = struct.unpack_from("<II", raw, 0)
    if width <= 0 or height <= 0 or width > 4096 or height > 4096:
        raise MapFormatError(f"implausible map size {width}x{height}")
    cells = width * height
    expected = 8 + cells * CELL_BYTES * 2
    if len(raw) < expected:
        raise MapFormatError(
            f"map binary truncated: got {len(raw)} bytes, need {expected} for {width}x{height}"
        )

    layer_types: list[bytes] = []
    layer_profiles: list[bytes] = []
    markers: list[MapMarker] = []
    for layer in range(2):
        base = 8 + layer * cells * CELL_BYTES
        types = bytearray(cells)
        profiles = bytearray(cells * PROFILE_LEN)
        for i in range(cells):
            o = base + i * CELL_BYTES
            t = raw[o + 2]
            types[i] = t
            profiles[i * PROFILE_LEN:(i + 1) * PROFILE_LEN] = raw[o + 3:o + 3 + PROFILE_LEN]
            if t in MARKER_TYPES:
                col, row = divmod(i, height)   # column-major index = col * height + row
                tile_id = struct.unpack_from("<H", raw, o)[0]
                markers.append(MapMarker(type=t, layer=layer, x=col * CELL_SIZE,
                                         y=row * CELL_SIZE, value=tile_id, col=col, row=row))
        layer_types.append(bytes(types))
        layer_profiles.append(bytes(profiles))

    m = DecodedMap(key=key, width=width, height=height,
                   layer_types=layer_types, layer_profiles=layer_profiles,
                   markers=markers, source=source)
    _extract_platforms(m)
    return m


def _looks_like_map(raw: bytes) -> bool:
    if len(raw) < 8:
        return False
    w, h = struct.unpack_from("<II", raw, 0)
    if w <= 0 or h <= 0 or w > 4096 or h > 4096:
        return False
    return len(raw) >= 8 + w * h * CELL_BYTES * 2


def _extract_platforms(m: DecodedMap) -> None:
    """Derive walkable platforms from terrain cells.

    Cell index is column-major (x * height + y) as used by go_client RVA 0xA9F70.
    A horizontal run of terrain cells (type 1/2) becomes one platform; its top
    surface is row*32 + median of the valid (<=32) profile bytes of the run.
    """
    pid = 0
    platforms: list[MapPlatform] = []
    for layer in range(2):
        types = m.layer_types[layer]
        profiles = m.layer_profiles[layer]
        for row in range(m.height):
            col = 0
            while col < m.width:
                idx = col * m.height + row
                t = types[idx]
                if t in TERRAIN_TYPES:
                    start = col
                    surfaces: list[int] = []
                    while col < m.width:
                        idx = col * m.height + row
                        if types[idx] not in TERRAIN_TYPES:
                            break
                        prof = profiles[idx * PROFILE_LEN:(idx + 1) * PROFILE_LEN]
                        valid = [b for b in prof if b <= 32]
                        if valid:
                            surfaces.extend(valid)
                        col += 1
                    if surfaces:
                        mid = sorted(surfaces)[len(surfaces) // 2]
                        platforms.append(MapPlatform(
                            id=pid, x1=start * m.cell_size, x2=col * m.cell_size,
                            y=round(row * m.cell_size + mid, 2), layer=layer, row=row,
                        ))
                        pid += 1
                    continue
                col += 1
    m.platforms = platforms


def render_map_png(m: DecodedMap, max_width: int = 1600, max_height: int = 1200) -> bytes:
    """Render terrain silhouette PNG (world units scaled to fit max dimensions)."""
    world_w = max(1.0, m.world_width)
    world_h = max(1.0, m.world_height)
    scale = min(max_width / world_w, max_height / world_h)
    scale = max(scale, 0.01)
    out_w = max(1, int(round(world_w * scale)))
    out_h = max(1, int(round(world_h * scale)))
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return _render_simple_png(m)
    img = Image.new("RGBA", (out_w, out_h), BACKGROUND)
    draw = ImageDraw.Draw(img)
    for layer in range(2):
        types = m.layer_types[layer]
        profiles = m.layer_profiles[layer]
        for col in range(m.width):
            base_idx = col * m.height
            for row in range(m.height):
                t = types[base_idx + row]
                color = PALETTE.get((layer, t))
                if color is None:
                    if t in (0, 255):
                        continue
                    color = (150, 150, 150, 255)
                prof = profiles[(base_idx + row) * PROFILE_LEN:(base_idx + row + 1) * PROFILE_LEN]
                x0 = col * m.cell_size
                y0 = row * m.cell_size
                # draw per-column vertical spans between the surface height and
                # the bottom of the cell (GoC's CPU rasterizer fills the block)
                run_start = None
                run_max = 0
                for k in range(PROFILE_LEN + 1):
                    hv = prof[k] if k < PROFILE_LEN else 255
                    valid = hv <= 32
                    if valid:
                        if run_start is None:
                            run_start = k
                            run_max = hv
                        else:
                            run_max = max(run_max, hv)
                    elif run_start is not None:
                        sx = int(round((x0 + run_start) * scale))
                        ex = int(round((x0 + k) * scale))
                        sy = int(round((y0 + run_max) * scale))
                        ey = int(round((y0 + m.cell_size) * scale))
                        if ex <= sx:
                            ex = sx + 1
                        if ey <= sy:
                            ey = sy + 1
                        draw.rectangle([sx, sy, ex, ey], fill=color)
                        run_start = None
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _render_simple_png(m: DecodedMap) -> bytes:
    """Dependency-free fallback: 1 pixel per cell, coloured by top layer type."""
    w, h = m.width, m.height
    rows = []
    for row in range(h):
        line = bytearray([0])  # filter type 0
        for col in range(w):
            idx = col * h + row
            t1 = m.layer_types[1][idx]
            t0 = m.layer_types[0][idx]
            color = BACKGROUND[:3]
            if t1 in TERRAIN_TYPES or t0 in TERRAIN_TYPES:
                pair = (1, t1) if t1 in TERRAIN_TYPES else (0, t0)
                color = PALETTE.get(pair, (150, 150, 150, 255))[:3]
            line.extend(color)
        rows.append(bytes(line))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 6))
    png += chunk(b"IEND", b"")
    return png
