"""Tests for map binary decoding, raw packet framing and GoC state ingestion."""
from __future__ import annotations

import base64
import gzip
import json
import os
import shutil
import struct
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

from app.game.map_decoder import (
    MapFormatError,
    decode_map_binary,
    parse_goc_map_envelope,
    parse_go_frame_map_binary,
    render_map_png,
)
from app.game.map_service import MapService
from app.game.monster_data import (
    EMBEDDED_MONSTER_NAMES,
    MonsterCatalog,
    build_vietnamese_name_map,
    parse_prj_monsters,
    parse_worldmap_names,
    template_level,
)
from app.game.navigator import PlatformNavigator
from app.net.game_packet_decoder import (
    GamePacketDecoder,
    build_batch,
    decode_stream,
    special_event_for,
)
from app.net.live_protocol import (
    decode_entity_update,
    decode_hpmp_update,
    decode_live_frame,
    decode_live_udp,
    is_live_frame,
    monster_name,
)
from app.net.packet_capture import PacketInfo, TcpReassembler, classify_direction
from app.net.goc_protocol import (
    MSG_GAME_STATE,
    MSG_MAP_BINARY,
    MSG_MONSTER_UPDATE,
    decode_goc_frame,
    decode_hpmp_update,
)

REAL_MAP_DIR = Path(r"C:\VTCZone\Games\Ghost_Online_PC_VTC\data\Map")
PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Helpers building synthetic protocol data
# ---------------------------------------------------------------------------

def make_cell(tile_id: int = 0, ctype: int = 0, profile=255) -> bytes:
    """36-byte map cell: u16 tile_id, u8 type, profile[32], 1 reserved byte."""
    if isinstance(profile, int):
        prof = bytes([profile] * 32)
    else:
        prof = bytes(profile)
    assert len(prof) == 32
    return struct.pack("<HB", tile_id, ctype) + prof + b"\x00"


def build_synthetic_map(width: int = 4, height: int = 3) -> bytes:
    """4x3 map: terrain platform on layer 0 row 1, marker on layer 1 (2,2)."""
    def layer(spec: dict) -> bytes:
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = spec.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)

    layer0 = {(c, 1): (10 + c, 1, 8) for c in range(width)}
    layer1 = {(2, 2): (77, 4, 255)}
    return struct.pack("<II", width, height) + layer(layer0) + layer(layer1)


# Irregular terrain cells (col, row, profile) unlikely to collide with real maps.
IRREGULAR_CELLS = [
    (5, 1, 30), (12, 3, 5), (20, 6, 17), (28, 2, 27), (35, 8, 12), (42, 4, 22),
    (50, 9, 30), (60, 5, 3), (65, 7, 19), (70, 4, 25), (74, 9, 9), (77, 6, 14),
]
IRREGULAR_POINTS = [(c * 32 + 16, r * 32 + p) for c, r, p in IRREGULAR_CELLS]


def build_nav_map(width: int = 16, height: int = 14) -> bytes:
    """Synthetic map for navigator tests.

    * low platform:  row 10, cols 1..5  -> y = 336, x 32..192
    * high platform: row 0,  cols 2..4  -> y = 16,  x 64..160
      (gap 320 > high-jump reach 300 -> only the rope connects the two)
    * rope markers (type 4): col 3, rows 1..9 -> x=112, y 32..320
    * lower platform: row 12, cols 6..8 -> y = 400, x 192..288
    """
    def layer(spec: dict) -> bytes:
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = spec.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)

    layer0_spec = {}
    for c in range(1, 6):
        layer0_spec[(c, 10)] = (1, 1, 16)
    for c in range(2, 5):
        layer0_spec[(c, 0)] = (1, 1, 16)
    for c in range(6, 9):
        layer0_spec[(c, 12)] = (1, 1, 16)
    for r in range(1, 10):
        layer0_spec[(3, r)] = (0, 4, 255)
    return struct.pack("<II", width, height) + layer(layer0_spec) + layer({})


def build_stacked_map() -> bytes:
    """Two platforms with identical x range stacked vertically (rows 6 and 8).

    Upper: row 6, cols 2..7 -> y=208, x=64..256
    Lower: row 8, cols 2..7 -> y=272, x=64..256
    The lower platform is fully covered by the upper one, so the only way down
    is drop-down (Ctrl+Down).
    """
    width, height = 12, 14
    def layer(spec: dict) -> bytes:
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = spec.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)
    spec = {}
    for c in range(2, 8):
        spec[(c, 6)] = (1, 1, 16)
        spec[(c, 8)] = (1, 1, 16)
    return struct.pack("<II", width, height) + layer(spec) + layer({})


def build_jump_map(high_row: int) -> bytes:
    """Two overlapping platforms: A row 10 cols 1..4, B row high_row cols 3..6."""
    width, height = 12, 14
    def layer(spec: dict) -> bytes:
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = spec.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)
    spec = {}
    for c in range(1, 5):
        spec[(c, 10)] = (1, 1, 16)
    for c in range(3, 7):
        spec[(c, high_row)] = (1, 1, 16)
    return struct.pack("<II", width, height) + layer(spec) + layer({})


def build_test_map(width: int = 80, height: int = 20) -> bytes:
    """80x20 map with irregular terrain cells at IRREGULAR_CELLS (layer 0)."""
    def layer(spec: dict) -> bytes:
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = spec.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)

    layer0 = {(c, r): (1 + c, 1, p) for c, r, p in IRREGULAR_CELLS}
    return struct.pack("<II", width, height) + layer(layer0) + layer({})


def build_game_state_frame(**kw) -> bytes:
    session = kw.get("session", 4242)
    hp, max_hp = kw.get("hp", 800), kw.get("max_hp", 1000)
    mp, max_mp = kw.get("mp", 300), kw.get("max_mp", 500)
    fury, max_fury = kw.get("fury", 5), kw.get("max_fury", 10)
    x, y = kw.get("x", 480.0), kw.get("y", 935.5)
    moving = kw.get("moving", 1)
    direction = kw.get("direction", 1)
    avatar_state = kw.get("avatar_state", 2)
    avatar_duration = kw.get("avatar_duration", 120)
    body = bytearray()
    body += struct.pack("<i", session)
    body += struct.pack("<iiii", hp, max_hp, mp, max_mp)
    body += struct.pack("<ii", fury, max_fury)
    body += struct.pack("<ff", x, y)
    body += bytes([moving & 0xFF, direction & 0xFF, avatar_state & 0xFF])
    body += struct.pack("<H", avatar_duration)
    body += struct.pack("<H", 0)  # monster count
    body += b"\x00" + struct.pack("<i", 0)
    return bytes([MSG_GAME_STATE]) + bytes(body)


def build_monster_update_frame(**kw) -> bytes:
    f = bytearray(0x34)
    f[0] = MSG_MONSTER_UPDATE
    struct.pack_into("<i", f, 1, kw.get("id", 101))
    struct.pack_into("<i", f, 5, kw.get("mtype", 1))
    struct.pack_into("<i", f, 0x11, kw.get("x", 560))
    struct.pack_into("<i", f, 0x15, kw.get("y", 930))
    struct.pack_into("<i", f, 9, kw.get("hp", 400))
    struct.pack_into("<i", f, 0xD, kw.get("max_hp", 400))
    f[0x19] = 1 if kw.get("alive", True) else 0
    struct.pack_into("<i", f, 0x1A, 0)
    for i in range(4):
        struct.pack_into("<H", f, 0x1E + i * 2, 0)
    for i in range(5):
        struct.pack_into("<H", f, 0x28 + i * 2, 0)
    name = str(kw.get("name", "Quái 1")).encode("utf-8")
    struct.pack_into("<H", f, 0x32, len(name))
    return bytes(f) + name + struct.pack("<iH", 0, 0)


def build_map_binary_frame(key: str, data: bytes, compressed: bool = True) -> bytes:
    blob = gzip.compress(data) if compressed else data
    kb = key.encode("utf-8")
    return bytes([MSG_MAP_BINARY]) + struct.pack("<H", len(kb)) + kb + struct.pack("<I", len(blob)) + blob


def build_party_invite_frame(session_id: int, name: str) -> bytes:
    """Logical frame 0x70 PartyInviteReq: i32 sessionID + u16 len + name."""
    nb = name.encode("utf-8")
    return bytes([0x70]) + struct.pack("<iH", session_id, len(nb)) + nb


def build_party_leave_frame(session_id: int) -> bytes:
    """Logical frame 0x72 PartyLeave: i32 sessionID."""
    return bytes([0x72]) + struct.pack("<i", session_id)


def build_party_disband_frame() -> bytes:
    """Logical frame 0x73 PartyDisband (no payload)."""
    return bytes([0x73])


def build_party_update_frame(party_id: int, members: list[tuple[int, int, int, str]]) -> bytes:
    """Logical frame 0x74 PartyUpdate; members = (slot, session_id, level, name)."""
    body = bytearray(bytes([0x74]) + struct.pack("<iH", party_id, len(members)))
    for slot, sid, level, name in members:
        nb = name.encode("utf-8")
        body += struct.pack("<biHH", slot, sid, level, len(nb)) + nb
    return bytes(body)


def build_party_hp_frame(session_id: int, max_hp: int, hp: int, max_mp: int, mp: int) -> bytes:
    """Logical frame 0x75 PartyHPUpdate: five i32 (sid, maxHP, HP, maxMP, MP)."""
    return bytes([0x75]) + struct.pack("<5i", session_id, max_hp, hp, max_mp, mp)


def build_response_dialog_frame(response_id: int) -> bytes:
    """Logical frame 0x17 ResponseDialog: i32 responseID."""
    return bytes([0x17]) + struct.pack("<i", response_id)


def build_player_chat_frame(name: str, message: str, channel: int = 0,
                            session_id: int = 0) -> bytes:
    """Logical frame 0x62 PlayerChat."""
    nb = name.encode("utf-8")
    mb = message.encode("utf-8")
    return (bytes([0x62, channel & 0xFF]) + struct.pack("<iH", session_id, len(nb)) + nb
            + struct.pack("<H", len(mb)) + mb)


def build_ident_map_a() -> bytes:
    """12x12 map: 8 terrain cells (row 5, cols 2..9) with surface y=176."""
    width, height = 12, 12
    spec = {(c, 5): (1, 1, 16) for c in range(2, 10)}
    def layer(sp):
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = sp.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)
    return struct.pack("<II", width, height) + layer(spec) + layer({})


def build_ident_map_b() -> bytes:
    """Decoy map matching the same points only under the legacy loose rule.

    Ground points sit at x offset 16 inside their column (y=175).  The decoy
    puts height 16 at profile byte 0 only (so the legacy "any profile byte in
    the column" check matches) and 255 at offset 16 (so exact-column matching
    fails).  Row 4 cols 4/6 carry height 12 at offset 0 (y=140) to loosely
    match the two hovering points.
    """
    width, height = 12, 12
    def layer(sp):
        out = bytearray()
        for col in range(width):
            for row in range(height):
                item = sp.get((col, row))
                out += make_cell(*item) if item is not None else make_cell()
        return bytes(out)
    spec = {}
    for c in range(2, 10):
        prof = [255] * 32
        prof[0] = 16
        spec[(c, 5)] = (1, 1, prof)
    for c in (4, 6):
        prof = [255] * 32
        prof[0] = 12
        spec[(c, 4)] = (1, 1, prof)
    return struct.pack("<II", width, height) + layer(spec) + layer({})


def build_ident_points() -> list[tuple[float, float]]:
    """8 ground points (surface 176 - 1) + 2 hovering points (y=140)."""
    pts = [(float(c * 32 + 16), 175.0) for c in range(2, 10)]
    pts += [(float(4 * 32 + 16), 140.0), (float(6 * 32 + 16), 140.0)]
    return pts


def build_raw_frame(opcode: int, payload: bytes = b"", header: int = 1) -> bytes:
    return struct.pack("<HHH", header, opcode, 6 + len(payload)) + payload


def build_live_entity_frame(slot: int, x: int, y: int, state: int = 1,
                            hp: int = 11619, uid: int = 0x03500217,
                            kind: int = 2, prev_x: int | None = None,
                            prev_y: int | None = None) -> bytes:
    """Build a live protocol 96-byte opcode 0x0038 entity frame.

    ``hp`` is the u32 at +64 (current monster HP, not a template id).
    State 2 (flying/destination move) carries current X/Y at +20 and the
    previous X/Y at +32.
    """
    b = bytearray(96)
    struct.pack_into("<HHH", b, 0, 0x0105, 0x0038, 96)
    struct.pack_into("<H", b, 6, 413)
    b[12] = state
    struct.pack_into("<I", b, 16, slot)
    if state == 9:
        struct.pack_into("<f", b, 28, 7.0)
        struct.pack_into("<HH", b, 32, x, y)
        struct.pack_into("<I", b, 88, uid)
        struct.pack_into("<I", b, 92, kind)
        return bytes(b)
    b[24] = 0xFF
    struct.pack_into("<f", b, 28, 2.6 if state == 1 else 0.0)
    if state == 2:
        struct.pack_into("<HH", b, 20, x, y)
        struct.pack_into("<HH", b, 32, x if prev_x is None else prev_x,
                         y if prev_y is None else prev_y)
    else:
        struct.pack_into("<HH", b, 32, x, y)
    struct.pack_into("<f", b, 40, 5.2 if state == 1 else 0.0)
    struct.pack_into("<I", b, 64, hp)
    struct.pack_into("<I", b, 88, uid)
    struct.pack_into("<I", b, 92, kind)
    return bytes(b)


def build_minimal_prj(entries: list[tuple[int, str]]) -> bytes:
    """Build a minimal .prj containing monster spawn records (slot order)."""
    out = bytearray()
    for template, korean in entries:
        name = korean.encode("cp949")
        assert len(name) <= 20
        out += name.ljust(20, b"\x00")
        out += struct.pack("<I", template)
        out += b"\x01\x00\x00\x80\x3f"
        out += b"\x00" * 8
    return bytes(out)


def build_live_hpmp_batch(hp: int, mp: int, subtype: int = 0x0B) -> bytes:
    """Build the 37-byte 0x81 batch carrying nested op 0x0051 HP/MP update."""
    nested = (struct.pack("<HHH", 0x0105, 0x0051, 24) + struct.pack("<H", 0x016E)
              + b"\x00\x20\x00" + bytes([subtype]) + struct.pack("<II", hp, mp)
              + bytes.fromhex("5802100e"))
    assert len(nested) == 24
    batch_hdr = bytes.fromhex("b2000000000008")
    # outer length counts nested payload + 1 (frame_len = length + 12 = 37 bytes)
    return struct.pack("<HHH", 0x0018, 0x0081, len(nested) + 1) + batch_hdr + nested


def build_live_udp_pos(x: float, y: float, moving: bool = True, face: int = 1) -> bytes:
    """Build a live protocol UDP 0x0027 player position packet."""
    b = bytearray(48)
    struct.pack_into("<HHH", b, 0, 0x0105, 0x0027, 48)
    struct.pack_into("<H", b, 6, 0x015C)
    struct.pack_into("<I", b, 8, 81)
    struct.pack_into("<I", b, 12, 81)
    struct.pack_into("<ff", b, 16, x, y)
    struct.pack_into("<f", b, 24, 9.0 if moving else 0.0)
    b[28] = face
    return bytes(b)


# ---------------------------------------------------------------------------
# Map decoder tests
# ---------------------------------------------------------------------------

class MapDecoderTests(unittest.TestCase):
    def test_decode_raw_map_platforms_and_markers(self) -> None:
        raw = build_synthetic_map()
        m = decode_map_binary(raw, key="demo")
        self.assertEqual((m.width, m.height), (4, 3))
        self.assertEqual(m.cell_size, 32.0)
        self.assertEqual((m.world_width, m.world_height), (128.0, 96.0))
        self.assertEqual(len(m.platforms), 1)
        p = m.platforms[0]
        self.assertEqual((p.x1, p.x2, p.y, p.layer, p.row), (0.0, 128.0, 40.0, 0, 1))
        self.assertEqual(len(m.markers), 1)
        mk = m.markers[0]
        self.assertEqual((mk.type, mk.layer, mk.col, mk.row, mk.value), (4, 1, 2, 2, 77))
        self.assertEqual((mk.x, mk.y), (64.0, 64.0))
        self.assertEqual(m.type_at(0, 0, 1), 1)
        self.assertEqual(m.profile_at(0, 0, 1)[0], 8)

    def test_gzip_envelope_and_frame_helpers(self) -> None:
        raw = build_synthetic_map()
        gz = gzip.compress(raw)
        m = decode_map_binary(gz, key="gz")
        self.assertEqual((m.width, m.height), (4, 3))
        # GoC envelope: [u8 type][u16 keyLen][key][u32 dataLen][data]
        kb = b"envmap"
        env = bytes([97]) + struct.pack("<H", len(kb)) + kb + struct.pack("<I", len(gz)) + gz
        key, data = parse_goc_map_envelope(env)
        self.assertEqual((key, data), ("envmap", gz))
        m2 = decode_map_binary(env)
        self.assertEqual((m2.key, m2.width, m2.height), ("envmap", 4, 3))
        # frame helper (type 97): frame[0] is the type byte
        frame = build_map_binary_frame("frame_key", raw)
        key2, data2 = parse_go_frame_map_binary(frame)
        self.assertEqual(key2, "frame_key")
        self.assertEqual(decode_map_binary(data2, key=key2).width, 4)

    def test_invalid_map_raises(self) -> None:
        with self.assertRaises(MapFormatError):
            decode_map_binary(b"\x00" * 4)
        with self.assertRaises(MapFormatError):
            decode_map_binary(struct.pack("<II", 10, 10) + b"\x00" * 10)
        with self.assertRaises(MapFormatError):
            decode_map_binary(b"\x1f\x8bnot really gzip")

    def test_render_png(self) -> None:
        m = decode_map_binary(build_synthetic_map(), key="demo")
        png = render_map_png(m)
        self.assertTrue(png.startswith(PNG_SIG))
        w, h = struct.unpack(">II", png[16:24])
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)

    def test_service_ingest_and_snapshot(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="goc_map_"))
        try:
            svc = MapService(tmp)
            raw = build_synthetic_map()
            dm = svc.ingest_binary("demo", gzip.compress(raw), source="goc-packet")
            self.assertEqual(len(dm.platforms), 1)
            snap = svc.snapshot_for("demo")
            self.assertTrue(snap["available"])
            self.assertTrue(snap["ingested"])
            self.assertEqual(snap["platform_count"], 1)
            self.assertEqual(snap["world_width"], 128.0)
            self.assertEqual(snap["image_url"], "/api/map/demo/image")
            meta = svc.metadata("demo")
            self.assertEqual(meta["key"], "demo")
            self.assertEqual(len(meta["platforms"]), 1)
            self.assertTrue(svc.image_png("demo").startswith(PNG_SIG))
            # bad ingest must raise and not destroy the previously ingested map
            with self.assertRaises(MapFormatError):
                svc.ingest_binary("demo", b"garbage", source="bad")
            self.assertEqual(svc.snapshot_for("demo")["width"], 4)
            # unknown map
            self.assertFalse(svc.snapshot_for("does_not_exist")["available"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_live_map_identify_strict_exact_column(self) -> None:
        """Auto map detection must use exact-column terrain matching.

        The legacy loose check matches the decoy (all 10 points), while the
        strict detector picks the map the entities are actually standing on.
        """
        from app.game.live_map_detect import identify_map_strict
        tmp = Path(tempfile.mkdtemp(prefix="goc_ident_strict_"))
        mapdir = tmp / "maps"
        mapdir.mkdir()
        try:
            (mapdir / "map_a.map").write_bytes(build_ident_map_a())
            (mapdir / "map_b.map").write_bytes(build_ident_map_b())
            pts = build_ident_points()
            with unittest.mock.patch("app.game.map_service.DEFAULT_GAME_MAP_DIRS", []):
                svc = MapService(tmp, map_dir=mapdir)
            # legacy behaviour (kept unchanged): loose matching picks decoy
            old = svc.identify_map(pts)
            self.assertIsNotNone(old)
            self.assertEqual(old["key"], "map_b")
            # strict detector picks the real map (8 ground hits, 2 hover ignored)
            strict = identify_map_strict(pts, svc._map_files())
            self.assertIsNotNone(strict)
            self.assertEqual(strict["key"], "map_a")
            self.assertEqual((strict["hits"], strict["total"], strict["second"]),
                             (8, 10, 0))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_identify_map_from_points(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="goc_ident_"))
        mapdir = tmp / "maps"
        mapdir.mkdir()
        try:
            (mapdir / "flat_test.map").write_bytes(build_test_map(80, 20))
            svc = MapService(tmp, map_dir=mapdir)
            pts = [(float(x), float(y)) for x, y in IRREGULAR_POINTS[:8]]
            res = svc.identify_map(pts)
            self.assertIsNotNone(res)
            self.assertEqual(res["key"], "flat_test")
            self.assertEqual(res["hits"], 8)
            # too few points -> None
            self.assertIsNone(svc.identify_map(pts[:3]))
            # points far from any terrain -> None
            off = [(x, 3.0) for x, _ in pts]
            self.assertIsNone(svc.identify_map(off))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless((REAL_MAP_DIR / "t14_s8.map").is_file(), "real game map files not installed")
    def test_identify_real_hunting_map(self) -> None:
        points = [
            (2580, 853), (3275, 942), (138, 912), (2566, 1110), (1979, 1021), (3548, 912),
            (1098, 914), (3717, 869), (1618, 979), (3061, 935), (2956, 736), (3476, 923),
            (2949, 735), (3460, 926), (4527, 521), (3815, 833), (2690, 760), (2433, 1176),
            (3246, 749), (2409, 1181), (3462, 722), (540, 914), (1795, 1201), (2964, 737),
            (4194, 697), (1036, 911), (4044, 709), (2099, 1019), (2738, 968), (2486, 933),
            (4048, 708), (814, 906),
        ]
        tmp = Path(tempfile.mkdtemp(prefix="goc_ident_real_"))
        try:
            svc = MapService(tmp, map_dir=REAL_MAP_DIR)
            res = svc.identify_map(points)
            self.assertIsNotNone(res)
            self.assertEqual(res["key"], "t14_s8")
            self.assertEqual(res["hits"], 32)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless((REAL_MAP_DIR / "t32_s2.map").is_file(), "real game map files not installed")
    def test_real_t32_s2_map(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="goc_realmap_"))
        try:
            svc = MapService(tmp, map_dir=REAL_MAP_DIR)
            self.assertGreater(len(svc.list_maps()), 100)
            dm = svc.load("t32_s2")
            self.assertIsNotNone(dm)
            self.assertEqual((dm.width, dm.height), (80, 50))
            self.assertEqual((dm.world_width, dm.world_height), (2560.0, 1600.0))
            # known ground platform at row 29: y = 29*32 + 8 = 936
            self.assertTrue(any(p.row == 29 and abs(p.y - 936.0) < 1.0 for p in dm.platforms))
            png = svc.image_png("t32_s2")
            self.assertIsNotNone(png)
            self.assertTrue(png.startswith(PNG_SIG))
            self.assertGreater(len(png), 500)
            md = svc.map_data_for_pathfinder("t32_s2")
            self.assertEqual(md.key, "t32_s2")
            self.assertEqual(md.width, 2560)
            self.assertGreater(len(md.platforms), 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Raw game packet framing tests
# ---------------------------------------------------------------------------

class GamePacketDecoderTests(unittest.TestCase):
    def test_single_and_incremental_frames(self) -> None:
        dec = GamePacketDecoder()
        frame = build_raw_frame(0x42, b"abc")
        self.assertEqual(dec.feed(frame[:4], "server"), [])
        pkts = dec.feed(frame[4:], "server")
        self.assertEqual(len(pkts), 1)
        self.assertEqual(pkts[0].opcode, 0x42)
        self.assertEqual(pkts[0].data, frame)
        self.assertEqual(special_event_for(0x42), "game_entered")
        self.assertEqual(special_event_for(0x73D), "captcha")
        self.assertEqual(special_event_for(0x14), "char_selected")
        self.assertEqual(special_event_for(0x5B), "log_packet")
        self.assertIsNone(special_event_for(0x999))

    def test_batch_unwrap_and_skip_header_0x20(self) -> None:
        nested = build_raw_frame(0x14, b"\x01") + build_raw_frame(0x38, b"\x02\x03")
        batch = build_batch(nested)
        pkts = decode_stream(batch, "server")
        self.assertEqual([p.opcode for p in pkts], [0x14, 0x38])
        # batch frames whose header word is 0x0020 are ignored by GoC
        ignored = build_batch(nested, header=0x0020)
        self.assertEqual(decode_stream(ignored, "server"), [])

    def test_directions_have_separate_buffers(self) -> None:
        dec = GamePacketDecoder()
        s = build_raw_frame(0x42, b"srv")
        c = build_raw_frame(0x51, b"cli")
        out_s = dec.feed(s[:3], "server")
        out_c = dec.feed(c, "client")
        self.assertEqual([p.opcode for p in out_c], [0x51])
        out_s += dec.feed(s[3:], "server")
        self.assertEqual([p.opcode for p in out_s], [0x42])
        self.assertEqual(dec.stats["frames"], 2)


# ---------------------------------------------------------------------------
# GoC logical protocol tests
# ---------------------------------------------------------------------------

class GocProtocolTests(unittest.TestCase):
    def test_decode_game_state(self) -> None:
        frame = build_game_state_frame(hp=777, mp=222, x=512.5, y=935.25, direction=-1)
        d = decode_goc_frame(frame)
        self.assertEqual(d["type"], MSG_GAME_STATE)
        self.assertEqual(d["session_id"], 4242)
        self.assertEqual((d["hp"], d["max_hp"], d["mp"], d["max_mp"]), (777, 1000, 222, 500))
        self.assertEqual((d["fury"], d["max_fury"]), (5, 10))
        self.assertAlmostEqual(d["x"], 512.5)
        self.assertAlmostEqual(d["y"], 935.25, places=3)
        self.assertTrue(d["is_moving"])
        self.assertEqual(d["direction"], -1)
        self.assertEqual(d["avatar_state"], 2)
        self.assertEqual(d["avatar_duration"], 120)
        self.assertEqual(d["monster_count"], 0)
        # truncated frame returns error dict rather than raising
        short = decode_goc_frame(frame[:10])
        self.assertEqual(short["type"], MSG_GAME_STATE)
        self.assertIn("error", short)

    def test_decode_monster_update(self) -> None:
        frame = build_monster_update_frame(id=555, mtype=3, x=600, y=931, hp=350, max_hp=500,
                                           name="Sói Boss")
        d = decode_goc_frame(frame)
        self.assertEqual(d["type"], MSG_MONSTER_UPDATE)
        self.assertEqual(d["id"], 555)
        self.assertEqual(d["monster_type"], 3)
        self.assertEqual((d["x"], d["y"]), (600, 931))
        self.assertEqual((d["hp"], d["max_hp"]), (350, 500))
        self.assertTrue(d["alive"])
        self.assertEqual(d["name"], "Sói Boss")
        self.assertTrue(d["is_boss"])

    def test_decode_map_binary_and_hpmp(self) -> None:
        raw = build_synthetic_map()
        frame = build_map_binary_frame("t99_s1", raw)
        d = decode_goc_frame(frame)
        self.assertEqual(d["type"], MSG_MAP_BINARY)
        self.assertEqual(d["map_key"], "t99_s1")
        self.assertEqual(d["data"][:2], b"\x1f\x8b")
        hpmp = decode_hpmp_update(bytes([0]) + struct.pack("<iii", 800, 300, 5))
        self.assertEqual(hpmp, {"a": 800, "b": 300, "c": 5})
        self.assertIsNone(decode_hpmp_update(b"\x00\x01"))


# ---------------------------------------------------------------------------
# Live Ghost Online VTC protocol tests (Npcap capture decoder)
# ---------------------------------------------------------------------------

class MonsterDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="goc_monster_"))
        self.proj = self.tmp / "data" / "Project"
        self.proj.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_template_level_helper(self) -> None:
        self.assertEqual(template_level(1000101), 1)
        self.assertEqual(template_level(1005601), 56)
        self.assertEqual(template_level(1014603), 146)
        self.assertEqual(template_level(0), 0)

    def test_parse_prj_monsters_extracts_slot_order_and_korean_names(self) -> None:
        entries = [
            (1005601, "아귀"),
            (1005601, "아귀"),
            (1005701, "왕깨부리"),
            (1005901, "우인귀"),
        ]
        parsed = parse_prj_monsters(build_minimal_prj(entries))
        self.assertEqual([(e["template"], e["korean"], e["level"]) for e in parsed],
                         [(1005601, "아귀", 56), (1005601, "아귀", 56),
                          (1005701, "왕깨부리", 57), (1005901, "우인귀", 59)])

    def test_catalog_resolves_slots_via_map_prj_and_embedded_vietnamese_names(self) -> None:
        (self.proj / "t49_s2.prj").write_bytes(build_minimal_prj(
            [(1014603, "백야비")] * 6
            + [(1014703, "악혼흑귀")] * 13
            + [(1014704, "적참수귀")] * 13
        ))
        cat = MonsterCatalog(game_dirs=[self.tmp], map_dirs=[])
        self.assertEqual(cat.identity("t49_s2", 0), (1014603, "YabiTrắng", "백야비"))
        self.assertEqual(cat.identity("t49_s2", 6), (1014703, "QuỷHắcÁc", "악혼흑귀"))
        self.assertEqual(cat.identity("t49_s2", 31), (1014704, "QuỷXửTrảmĐỏ", "적참수귀"))
        self.assertEqual(cat.identity("t49_s2", 99)[0], 0)
        self.assertEqual(cat.identity("missing_map", 0)[0], 0)

    def test_real_game_prj_and_worldmap_mapping(self) -> None:
        prj = Path(r"C:\VTCZone\Games\Ghost_Online_PC_VTC\data\Project\t49_s2.prj")
        if not prj.is_file():
            self.skipTest("game data not installed")
        cat = MonsterCatalog(map_dirs=[r"C:\VTCZone\Games\Ghost_Online_PC_VTC\data\Map"])
        self.assertEqual(cat.identity("t49_s2", 0)[1], "YabiTrắng")
        self.assertEqual(cat.identity("t49_s2", 6)[1], "QuỷHắcÁc")
        self.assertEqual(cat.identity("t49_s2", 19)[1], "QuỷXửTrảmĐỏ")
        self.assertEqual(cat.identity("t14_s8", 0)[1], "NgạQuỷ")
        self.assertEqual(cat.identity("t14_s8", 11)[1], "QuỷLửaVương")
        self.assertEqual(cat.identity("t14_s8", 21)[1], "QuỷNhânNgưu")
        self.assertEqual(len(parse_prj_monsters(prj.read_bytes())), 32)
        self.assertGreater(len(EMBEDDED_MONSTER_NAMES), 200)


class LiveProtocolTests(unittest.TestCase):
    def test_entity_update_and_clear(self) -> None:
        frame = build_live_entity_frame(slot=16, x=638, y=913, state=1, hp=11619,
                                        uid=0x03500217, kind=2)
        self.assertTrue(is_live_frame(frame))
        d = decode_live_frame(frame)
        self.assertEqual(d["opcode"], 0x0038)
        self.assertEqual(d["kind"], "entity_update")
        self.assertEqual(d["slot"], 16)
        self.assertEqual((d["x"], d["y"]), (638.0, 913.0))
        self.assertEqual(d["hp"], 11619)
        self.assertNotIn("template", d)
        self.assertEqual(d["uid"], 0x03500217)
        self.assertEqual(d["entity_kind"], 2)
        self.assertEqual(d["state"], 1)
        idle = decode_entity_update(build_live_entity_frame(slot=3, x=100, y=200, state=0))
        self.assertEqual(idle["kind"], "entity_update")
        self.assertEqual(idle["state"], 0)
        # state 2 = flying/destination move: current X/Y at +20, previous at +32
        fly = decode_entity_update(build_live_entity_frame(
            slot=6, x=472, y=615, state=2, hp=604722, prev_x=438, prev_y=625))
        self.assertEqual(fly["kind"], "entity_update")
        self.assertTrue(fly["is_fly_state"])
        self.assertEqual((fly["x"], fly["y"]), (472.0, 615.0))
        self.assertEqual((fly["prev_x"], fly["prev_y"]), (438.0, 625.0))
        self.assertEqual(fly["hp"], 604722)
        # combat states (3/6/7) use the standard layout and are updates too
        hit = decode_entity_update(build_live_entity_frame(
            slot=26, x=1188, y=1442, state=7, hp=647250))
        self.assertEqual(hit["kind"], "entity_update")
        self.assertEqual((hit["state"], hit["x"], hit["y"], hit["hp"]),
                         (7, 1188.0, 1442.0, 647250))
        clear = decode_live_frame(build_live_entity_frame(slot=4, x=151, y=911, state=9))
        self.assertEqual(clear["kind"], "entity_clear")
        self.assertEqual(clear["slot"], 4)
        # non-live data is rejected
        self.assertFalse(is_live_frame(b"\x01\x00\x81\x00\x25\x00"))
        self.assertIsNone(decode_live_frame(b"\x01\x00\x81\x00"))
        # 7-digit monster template names (slot -> map .prj -> Vietnamese name)
        self.assertEqual(monster_name(1005601), "NgạQuỷ")
        self.assertEqual(monster_name(1005701), "QuỷLửaVương")
        self.assertEqual(monster_name(1005901), "QuỷNhânNgưu")
        self.assertEqual(monster_name(1014603), "YabiTrắng")
        self.assertEqual(monster_name(1014703), "QuỷHắcÁc")
        self.assertEqual(monster_name(1014704), "QuỷXửTrảmĐỏ")
        self.assertEqual(monster_name(9999), "Quái #9999")

    def test_hpmp_update(self) -> None:
        batch = build_live_hpmp_batch(7694, 1946)
        packets = decode_stream(batch, "server")
        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0].opcode, 0x0051)
        d = decode_live_frame(packets[0].data)
        self.assertEqual(d["kind"], "hpmp_update")
        self.assertEqual(d["hp"], 7694)
        self.assertEqual(d["mp"], 1946)
        # subtype 0x04 carries unrelated packed data instead of MP
        d2 = decode_live_frame(decode_stream(build_live_hpmp_batch(8631, 50798596, 0x04), "server")[0].data)
        self.assertEqual(d2["hp"], 8631)
        self.assertIsNone(d2["mp"])
        self.assertIsNone(decode_hpmp_update(b"\x05\x01"))

    def test_udp_player_position(self) -> None:
        d = decode_live_udp(build_live_udp_pos(210.0, 909.5, moving=True, face=1))
        self.assertEqual(d["kind"], "player_position")
        self.assertEqual(d["opcode"], 0x0027)
        self.assertAlmostEqual(d["x"], 210.0)
        self.assertAlmostEqual(d["y"], 909.5)
        self.assertTrue(d["moving"])
        self.assertEqual(d["direction"], 1)
        left = decode_live_udp(build_live_udp_pos(150.0, 913.0, moving=False, face=0xFF))
        self.assertFalse(left["moving"])
        self.assertEqual(left["direction"], -1)
        self.assertEqual(decode_live_udp(b"junk")["kind"] if decode_live_udp(b"junk") else None, None)

    def test_packet_capture_helpers(self) -> None:
        self.assertEqual(classify_direction(49900, 15101, {15101}), "client")
        self.assertEqual(classify_direction(15101, 49900, {15101}), "server")
        self.assertEqual(classify_direction(49900, 15101), "client")
        r = TcpReassembler()
        p1 = PacketInfo(direction="server", src="a", dst="b", sport=1, dport=2, proto="TCP",
                        seq=100, payload=b"abc", length=3)
        self.assertEqual(r.feed(p1), b"abc")
        dup = PacketInfo(direction="server", src="a", dst="b", sport=1, dport=2, proto="TCP",
                         seq=100, payload=b"abc", length=3)
        self.assertEqual(r.feed(dup), b"")
        nxt = PacketInfo(direction="server", src="a", dst="b", sport=1, dport=2, proto="TCP",
                         seq=103, payload=b"de", length=2)
        self.assertEqual(r.feed(nxt), b"de")


class HudOcrTests(unittest.TestCase):
    def test_ocr_hud_synthetic(self) -> None:
        try:
            import cv2  # noqa: F401
            import numpy as np
        except Exception:
            self.skipTest("numpy/cv2 not installed")
        from app.game.hud_ocr import TEMPLATES, _to_mask, ocr_hud
        from app.game.live_hud import discover_character_name

        img = np.full((768, 1024, 3), 40, dtype=np.uint8)

        def draw_num(s: str, slots: list[int], y: int) -> None:
            for ch, x in zip(s.rjust(len(slots)), slots):
                t = _to_mask(TEMPLATES[ch][0])
                region = img[y:y + 8, x:x + 5]
                region[t > 0] = (255, 255, 255)

        cur_slots = [185, 191, 197, 203]
        max_slots = [212, 218, 224, 230]
        draw_num("7694", cur_slots, 8)
        draw_num("8675", max_slots, 8)
        draw_num("1946", cur_slots, 22)
        draw_num("9753", max_slots, 22)
        # level 151 at x 54, 60, 66, y 28 (templates from HUD)
        for ch, x in (("1", 54), ("5", 60), ("1", 66)):
            t = _to_mask(TEMPLATES[ch][0])
            img[28:36, x:x + 5][t > 0] = (255, 255, 255)
        # fury bar ~25% red fill
        img[36:39, 82:82 + 40] = (0, 0, 255)
        res = ocr_hud(img)
        self.assertIsNotNone(res)
        self.assertEqual((res["hp"], res["hp_max"]), (7694, 8675))
        self.assertEqual((res["mp"], res["mp_max"]), (1946, 9753))
        self.assertEqual(res["level"], 151)
        self.assertAlmostEqual(res["fury_pct"], 25, delta=1)
        # wrong image size -> None
        self.assertIsNone(ocr_hud(np.zeros((100, 100, 3), dtype=np.uint8)))

        # character name from game data/<slot>_<Name>.oqd
        tmp = Path(tempfile.mkdtemp(prefix="goc_gamedir_"))
        try:
            (tmp / "data").mkdir()
            (tmp / "data" / "0_TestChar.oqd").write_bytes(b"")
            with unittest.mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GOC_GAME_DIR", None)
                self.assertEqual(discover_character_name([tmp]), "TestChar")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Screen capture preference (BitBlt first, PrintWindow only as fallback)
# ---------------------------------------------------------------------------

class CapturePreferenceTests(unittest.TestCase):
    def test_capture_window_prefers_bitblt_without_printwindow(self) -> None:
        import numpy as np
        from app.winapi.capture import ScreenCapture
        cap = ScreenCapture()
        fake = np.full((4, 4, 3), 7, dtype=np.uint8)
        with unittest.mock.patch("app.winapi.capture.u.IS_WINDOWS", True), \
                unittest.mock.patch.object(ScreenCapture, "capture_client", return_value=fake) as cc, \
                unittest.mock.patch.object(ScreenCapture, "_capture_print_window") as pw:
            out = cap.capture_window(1234)
        self.assertIs(out, fake)
        cc.assert_called_once_with(1234)
        pw.assert_not_called()

    def test_capture_window_falls_back_to_printwindow_when_bitblt_empty(self) -> None:
        import numpy as np
        from app.winapi.capture import ScreenCapture
        cap = ScreenCapture()
        empty = np.zeros((4, 4, 3), dtype=np.uint8)
        fake = np.full((4, 4, 3), 9, dtype=np.uint8)
        with unittest.mock.patch("app.winapi.capture.u.IS_WINDOWS", True), \
                unittest.mock.patch.object(ScreenCapture, "capture_client", return_value=empty), \
                unittest.mock.patch.object(ScreenCapture, "_capture_print_window", return_value=fake) as pw:
            out = cap.capture_window(1234)
        self.assertIs(out, fake)
        pw.assert_called_once_with(1234)


# ---------------------------------------------------------------------------
# Platform navigator (map reading / climbing / jumping / dropping)
# ---------------------------------------------------------------------------

class NavigatorTests(unittest.TestCase):
    def _nav(self, raw: bytes, key: str = "nav_test", **kw) -> PlatformNavigator:
        return PlatformNavigator(decode_map_binary(raw, key=key), **kw)

    def test_platform_extraction_matches_original_mapdata(self) -> None:
        # Original exe MapData builder: terrain runs per column merged by
        # endpoint distance, type-4 cells -> vertical rail segments.
        nav = self._nav(build_nav_map())
        low = nav.platform_at(100.0, 336.0)
        high = nav.platform_at(100.0, 16.0)
        lower = nav.platform_at(230.0, 400.0)
        self.assertGreaterEqual(low, 0)
        self.assertGreaterEqual(high, 0)
        self.assertGreaterEqual(lower, 0)
        self.assertEqual(len({low, high, lower}), 3)
        # low platform: row 10, cols 1..5 (world x 32..192, y 336)
        self.assertEqual((nav.platforms[low].col_x1, nav.platforms[low].col_x2), (1, 5))
        self.assertEqual((nav.platforms[low].x1, nav.platforms[low].x2), (32.0, 192.0))
        self.assertEqual(nav.platforms[low].type, 1)
        # rope markers (type 4) become two type-4 rail platforms at x=96/128
        rope_plats = [p for p in nav.platforms if p.type == 4]
        self.assertEqual(len(rope_plats), 2)
        self.assertEqual([p.col_x1 for p in rope_plats], [3, 4])
        self.assertEqual(len(nav.ropes), 1)
        self.assertAlmostEqual(nav.ropes[0].x, 112.0)
        self.assertAlmostEqual(nav.ropes[0].y_top, 32.0)
        self.assertAlmostEqual(nav.ropes[0].y_bottom, 320.0)
        # floor/tier identification helpers
        self.assertEqual(nav.floor_at(100.0, 336.0), low)
        self.assertEqual(nav.floor_at(100.0, 16.0), high)
        self.assertIn("#", nav.floor_label(low))
        self.assertTrue(nav.same_floor(100.0, 336.0, 150.0, 337.0))
        self.assertFalse(nav.same_floor(100.0, 336.0, 100.0, 16.0))

    def test_fall_and_downjump_edges(self) -> None:
        nav = self._nav(build_nav_map())
        low = nav.platform_at(100.0, 336.0)
        high = nav.platform_at(100.0, 16.0)
        lower = nav.platform_at(230.0, 400.0)
        # walking off the right edge of the low platform drops to the lower one
        fall = nav.find_path(100.0, 336.0, 230.0, 400.0)
        self.assertEqual(len(fall), 1)
        self.assertIn(fall[0].raw_action, ("WalkDown_R", "Fall_R"))
        self.assertEqual(fall[0].action, "fall_right")
        self.assertEqual(fall[0].dst, lower)
        self.assertAlmostEqual(fall[0].takeoff_x, 176.0)
        self.assertAlmostEqual(fall[0].land_x, 240.0)
        self.assertAlmostEqual(fall[0].land_y, 400.0)
        # the original PathFinder has no rope-climb edges: the 320px gap is
        # not traversable upward from the low platform
        self.assertEqual(nav.find_path(100.0, 336.0, 100.0, 16.0), [])
        # high -> low: drop through the type-1 platform (Ctrl+Down)
        down = nav.find_path(100.0, 16.0, 100.0, 336.0)
        self.assertTrue(down)
        self.assertEqual(down[0].action, "drop_down")
        self.assertIn(down[0].raw_action, ("DownJump", "DownJump_L", "DownJump_R"))
        self.assertEqual(down[0].dst, low)
        self.assertEqual(down[0].src, high)

    def test_jump_and_double_jump_edges(self) -> None:
        # A: row 10 cols 1..4 (y=336); B: row 6 cols 3..6 (y=208)
        nav = self._nav(build_jump_map(6))
        low = nav.platform_at(40.0, 336.0)
        high = nav.platform_at(170.0, 208.0)
        self.assertNotEqual(low, high)
        path = nav.find_path(40.0, 336.0, 170.0, 208.0)
        self.assertEqual(len(path), 1)
        self.assertEqual(path[0].action, "jump")
        self.assertEqual(path[0].raw_action, "JumpN_R")
        self.assertEqual((path[0].src, path[0].dst), (low, high))
        self.assertAlmostEqual(path[0].takeoff_x, 48.0)
        self.assertAlmostEqual(path[0].land_y, 208.0)
        self.assertGreater(path[0].gap, 0.0)
        # with jumping disabled (bot filter) the platform is unreachable
        self.assertEqual(nav.find_path(40.0, 336.0, 170.0, 208.0, allow_jump=False), [])

        # 256px climb: only the simulated double jump reaches (row 2)
        nav2 = self._nav(build_jump_map(2))
        path2 = nav2.find_path(40.0, 336.0, 112.0, 80.0)
        self.assertEqual([(s.action, s.raw_action) for s in path2],
                         [("double_jump", "DJ_JumpN_U")])
        self.assertEqual(nav2.find_path(40.0, 336.0, 112.0, 80.0,
                                        allow_double_jump=False), [])
        # SetDoubleJump(false) rebuilds the graph without DJ_* edges
        nav2.set_double_jump(False)
        self.assertFalse(nav2.double_jump_enabled())
        self.assertEqual(nav2.find_path(40.0, 336.0, 112.0, 80.0), [])
        nav2.set_double_jump(True)
        self.assertTrue(nav2.find_path(40.0, 336.0, 112.0, 80.0))

    def test_drop_down_through_stacked_platforms(self) -> None:
        nav = self._nav(build_stacked_map())
        upper = nav.floor_at(80.0, 208.0)
        lower = nav.floor_at(200.0, 272.0)
        self.assertNotEqual(upper, lower)
        # DownJump / DownJump_L / DownJump_R edges exist for type-1 platforms
        raws = {e.raw_action: e for e in nav.platforms[upper].edges if e.dst == lower}
        self.assertIn("DownJump", raws)
        self.assertIn("DownJump_R", raws)
        self.assertIn("DownJump_L", raws)
        self.assertEqual(raws["DownJump_R"].drift, 1)
        self.assertEqual(raws["DownJump_L"].drift, -1)
        drop_path = nav.find_path(80.0, 208.0, 200.0, 272.0)
        self.assertEqual([s.action for s in drop_path], ["drop_down"])
        self.assertEqual(drop_path[0].raw_action, "DownJump")
        self.assertEqual((drop_path[0].src, drop_path[0].dst), (upper, lower))
        self.assertAlmostEqual(drop_path[0].takeoff_x, 80.0)
        self.assertAlmostEqual(drop_path[0].land_y, 272.0)
        self.assertAlmostEqual(drop_path[0].land_x, 144.0)  # clamped toward goal
        # drop-down is part of the jump toggle
        self.assertEqual(nav.find_path(80.0, 208.0, 200.0, 272.0, allow_jump=False), [])

    @unittest.skipUnless((REAL_MAP_DIR / "t14_s8.map").is_file(), "real game map files not installed")
    def test_real_hunting_map_route_from_screenshot(self) -> None:
        dm = decode_map_binary((REAL_MAP_DIR / "t14_s8.map").read_bytes(), key="t14_s8")
        nav = PlatformNavigator(dm)
        # Screenshot scenario: player on right platform (4300, 972), target on
        # the middle platform (3061, 938).
        player_pid = nav.platform_at(4300.0, 972.0)
        target_pid = nav.platform_at(3061.0, 938.0)
        self.assertGreaterEqual(player_pid, 0)
        self.assertGreaterEqual(target_pid, 0)
        self.assertNotEqual(player_pid, target_pid)
        path = nav.find_path(4300.0, 972.0, 3061.0, 938.0)
        self.assertTrue(path, "no path found from player platform to target platform")
        # physics simulator picks the reachable jump edge (double jump here)
        self.assertIn(path[0].action, ("jump", "double_jump", "high_jump"))
        self.assertEqual(path[0].src, player_pid)
        self.assertEqual(path[-1].dst, target_pid)
        valid_actions = ("jump", "double_jump", "high_jump", "drop_down",
                         "fall_left", "fall_right", "rope_up", "rope_down")
        self.assertTrue(all(s.action in valid_actions for s in path))
        # the simulated route must have real heightfield landing coordinates
        self.assertTrue(all(s.land_y > 0 for s in path))
        self.assertLessEqual(len(path), 12)
        # reverse direction (target -> player) must also be navigable
        rev = nav.find_path(3061.0, 938.0, 4300.0, 972.0)
        self.assertTrue(rev)
        self.assertEqual(rev[-1].dst, player_pid)
        self.assertTrue(all(s.action in valid_actions for s in rev))

    def test_continuous_slope_is_one_floor(self) -> None:
        # Terrain slope crossing cell rows within one floor (profile heightfield)
        # must stay a single platform, not split into different "tiers".
        width, height = 3, 2
        def layer(spec):
            out = bytearray()
            for col in range(width):
                for row in range(height):
                    item = spec.get((col, row))
                    out += make_cell(*item) if item is not None else make_cell()
            return bytes(out)
        prof_r0 = [31] * 16 + [255] * 16          # y = 31 at x 0..15
        prof_r1a = [255] * 16 + [0] * 16          # y = 32 at x 16..31
        prof_r1b = [1] * 32                       # y = 33 at x 32..63
        prof_r1c = [2] * 32                       # y = 34 at x 64..95
        raw = struct.pack("<II", width, height) + layer({
            (0, 0): (1, 1, prof_r0),
            (0, 1): (1, 1, prof_r1a),
            (1, 1): (1, 1, prof_r1b),
            (2, 1): (1, 1, prof_r1c),
        }) + layer({})
        nav = PlatformNavigator(decode_map_binary(raw, key="slope"))
        self.assertGreaterEqual(len(nav.platforms), 1)
        p_left = nav.floor_at(5.0, 31.0)
        p_right = nav.floor_at(90.0, 34.0)
        self.assertEqual(p_left, p_right)
        self.assertTrue(nav.same_floor(5.0, 31.0, 90.0, 34.0))


# ---------------------------------------------------------------------------
# ApplicationService ingestion tests
# ---------------------------------------------------------------------------

class ServiceIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        from app.services.application import ApplicationService
        self.tmp = Path(tempfile.mkdtemp(prefix="goc_ingest_"))
        mapdir = self.tmp / "maps"
        mapdir.mkdir()
        (mapdir / "flat_test.map").write_bytes(build_test_map(80, 20))
        projdir = self.tmp / "data" / "Project"
        projdir.mkdir(parents=True)
        (projdir / "flat_test.prj").write_bytes(build_minimal_prj(
            [(1005701, "왕깨부리")] * 5 + [(1005901, "우인귀")] * 5
        ))
        self.svc = ApplicationService(root=self.tmp, simulate=True, log_level=40, console_log=False)

    def tearDown(self) -> None:
        self.svc.shutdown()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_goc_frames_update_player_monsters_map_and_pathfinder(self) -> None:
        svc = self.svc
        res = svc.ingest_goc_frame(build_game_state_frame(hp=812, x=480.0, y=935.0))
        self.assertTrue(res["ok"])
        self.assertTrue(res["applied"])
        st = svc.state.get()
        self.assertEqual(st.player.session_id, 4242)
        self.assertEqual(st.player.hp, 812)
        self.assertAlmostEqual(st.player.x, 480.0)
        self.assertTrue(st.connected and st.logged_in)

        res = svc.ingest_goc_frame(build_monster_update_frame(id=900, name="Quái thử", x=560, y=930))
        self.assertTrue(res["applied"])
        monsters = {m.id: m for m in svc.state.get().monsters}
        self.assertIn(900, monsters)
        self.assertEqual(monsters[900].name, "Quái thử")
        self.assertEqual((monsters[900].x, monsters[900].y), (560.0, 930.0))
        # dead update removes the monster
        res = svc.ingest_goc_frame(build_monster_update_frame(id=900, alive=False, hp=0))
        self.assertIn("removed", res)
        self.assertNotIn(900, {m.id for m in svc.state.get().monsters})

        # MapBinaryData frame (gzip) -> decode, set map, sync pathfinder
        raw = build_synthetic_map()
        res = svc.ingest_goc_frame(build_map_binary_frame("demo_map", raw))
        self.assertTrue(res["applied"])
        self.assertEqual(res["key"], "demo_map")
        self.assertEqual((res["width"], res["height"]), (4, 3))
        self.assertEqual(svc.state.get().map_key, "demo_map")
        self.assertEqual(svc.pathfinder.map_data.key, "demo_map")
        self.assertEqual(len(svc.pathfinder.map_data.platforms), 1)
        snap = svc.snapshot()
        self.assertTrue(snap["map"]["available"])
        self.assertEqual(snap["map"]["key"], "demo_map")
        self.assertEqual(snap["map"]["platform_count"], 1)
        self.assertGreaterEqual(snap["network"]["ingest"]["goc_frames"], 4)
        # prepare_map loads the decoded map for viewing
        meta = svc.prepare_map("demo_map")
        self.assertIsNotNone(meta)
        self.assertEqual(len(meta["platforms"]), 1)

    def test_live_entity_slot_resolves_monster_name_and_flying_state(self) -> None:
        svc = self.svc
        svc.state.set_map("flat_test")
        gx, gy = IRREGULAR_POINTS[0]  # standing on a flat_test terrain surface
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=3, x=gx, y=gy, state=1, hp=123456, uid=0x6000003, kind=2), "server")
        m = {m.slot: m for m in svc.state.get().monsters}[3]
        self.assertEqual((m.monster_type, m.name, m.hp, m.is_fly),
                         (1005701, "QuỷLửaVương", 123456, False))
        # state 2 flyer layout uses current X/Y at +20 and keeps fly flag
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=5, x=640, y=520, state=2, hp=222, uid=0x6000005, kind=6,
            prev_x=600, prev_y=500), "server")
        mons = {m.slot: m for m in svc.state.get().monsters}
        self.assertEqual((mons[5].monster_type, mons[5].name),
                         (1005901, "QuỷNhânNgưu"))
        self.assertTrue(mons[5].is_fly)
        self.assertEqual((mons[5].x, mons[5].y), (640.0, 520.0))
        # combat state for the same slot remains a monster update and stays fly
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=5, x=640, y=520, state=7, hp=200, uid=0x6000005, kind=6), "server")
        mons = {m.slot: m for m in svc.state.get().monsters}
        self.assertTrue(mons[5].is_fly)
        self.assertEqual(mons[5].hp, 200)

    def test_live_protocol_pipeline(self) -> None:
        svc = self.svc
        # 10 coalesced live 96-byte entity frames in one TCP payload
        payload = b"".join(
            build_live_entity_frame(slot=s, x=IRREGULAR_POINTS[s][0],
                                    y=IRREGULAR_POINTS[s][1], state=1,
                                    hp=11619 if s < 5 else 12116,
                                    uid=0x3500000 + s, kind=2 if s < 5 else 1)
            for s in range(10)
        )
        recs = svc.ingest_raw_packets(payload, "server")
        self.assertEqual(len(recs), 10)
        self.assertEqual(recs[0]["event"], "entity_update")
        self.assertFalse(svc.coordinator.snapshot()["captcha_pending"])
        monsters = {m.id: m for m in svc.state.get().monsters}
        self.assertEqual(len(monsters), 10)
        m = monsters[3]
        self.assertEqual((m.x, m.y), (float(IRREGULAR_POINTS[3][0]), float(IRREGULAR_POINTS[3][1])))
        self.assertEqual((m.slot, m.uid, m.kind), (3, 0x3500003, 2))
        # state 9 clears the slot
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=3, x=IRREGULAR_POINTS[3][0], y=IRREGULAR_POINTS[3][1], state=9), "server")
        self.assertNotIn(3, {m.id for m in svc.state.get().monsters})
        # UDP player position through the capture packet hook
        info = PacketInfo(direction="udp", src="10.0.0.2", dst="10.0.0.1",
                          sport=8000, dport=15199, proto="UDP",
                          payload=build_live_udp_pos(float(IRREGULAR_POINTS[0][0]), 328.0,
                                                     moving=True, face=1),
                          length=48)
        svc._on_capture_packet(info)
        p = svc.state.get().player
        self.assertEqual((p.x, p.y, p.direction), (float(IRREGULAR_POINTS[0][0]), 328.0, 1))
        self.assertTrue(p.is_moving)
        # background map identification from live entity coordinates
        deadline = time.time() + 6.0
        while time.time() < deadline:
            mons = {m.id: m for m in svc.state.get().monsters}
            if (svc.state.get().map_key == "flat_test" and mons.get(4) is not None
                    and mons[4].monster_type == 1005701):
                break
            time.sleep(0.05)
        self.assertEqual(svc.state.get().map_key, "flat_test")
        # once the map is known, slots resolve via flat_test.prj -> real names
        mons = {m.id: m for m in svc.state.get().monsters}
        self.assertEqual((mons[4].monster_type, mons[4].name), (1005701, "QuỷLửaVương"))
        self.assertEqual((mons[5].monster_type, mons[5].name), (1005901, "QuỷNhânNgưu"))
        snap = svc.snapshot()
        self.assertTrue(snap["map"]["available"])
        self.assertEqual(snap["map"]["key"], "flat_test")
        self.assertEqual(snap["network"]["live_slots"], 9)  # slots still tracked

    def test_live_hpmp_and_item_management_toggle(self) -> None:
        svc = self.svc
        svc.state.update_player(max_hp=8675, max_mp=9753)
        recs = svc.ingest_raw_packets(build_live_hpmp_batch(7694, 1946), "server")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["event"], "hpmp_update")
        p = svc.state.get().player
        self.assertEqual((p.hp, p.mp, p.max_hp, p.max_mp), (7694, 1946, 8675, 9753))
        # subtype 0x04: HP updated, MP preserved
        svc.ingest_raw_packets(build_live_hpmp_batch(7600, 50798596, 0x04), "server")
        p = svc.state.get().player
        self.assertEqual((p.hp, p.mp), (7600, 1946))
        # item management master toggle (default off -> bot start does not run inventory scan)
        self.assertFalse(svc.item_management.is_enabled())
        svc.bot_running = True
        try:
            self.assertFalse(svc.item_management.run_once())
        finally:
            svc.bot_running = False
        svc.apply_config("item", {"general": {"enable_item_management": True}})
        self.assertTrue(svc.item_management.is_enabled())
        svc.apply_config("item", {"general": {"enable_item_management": False}})
        self.assertFalse(svc.item_management.is_enabled())

    def test_combat_live_monsters_skill_and_patrol(self) -> None:
        from app.game.controllers import select_target
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.state.update_player(x=100.0, y=100.0, hp=100, max_hp=100, mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=7, name="NgạQuỷ", hp=0, max_hp=0, x=250.0, y=100.0,
                        alive=True, monster_type=11369, slot=7)
        svc.state.set_monsters([m])
        bot = svc.config.bot.bot
        # live monsters (hp=0, max_hp=0) must still be selectable as targets
        tgt = select_target([m], svc.state.get().player, bot)
        self.assertIsNotNone(tgt)
        self.assertEqual(tgt.id, 7)
        svc.bot_running = True
        try:
            svc.input.actions.clear()
            svc.combat._last_attack = 0.0
            svc.combat._skill_ready_at.clear()
            svc.combat._tick()
            st = svc.state.get()
            self.assertEqual(st.player.target_id, 7)
            self.assertEqual(st.player.state_name, "Attacking")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertTrue(keys)
            self.assertIn(keys[0], (67, 88, 90, 78))  # default skill keys C/X/Z/N
            # patrol counts live monsters as alive in its working area
            wp = {"x": 200.0, "y": 100.0, "dwell": 0, "use_attack_range": False,
                  "working_min_x": -300, "working_max_x": 300,
                  "working_min_y": -200, "working_max_y": 200}
            self.assertTrue(svc.patrol._in_working_area(m, wp, bot))
            self.assertFalse(svc.patrol._goal_reached(wp, bot))
            self.assertFalse(bool(svc.config.bot.patrol.get("patrol_use_waypoints")))
            svc.patrol_activate("flat_test", "default")
            self.assertTrue(bool(svc.config.bot.patrol.get("patrol_use_waypoints")))
        finally:
            svc.bot_running = False
            svc.state.set_monsters([])

    def test_buff_casts_sequentially_and_recasts_after_restart(self) -> None:
        from app.game import controllers as ctl
        svc = self.svc
        svc.apply_config("bot", {
            "bot": {"auto_buff": True},
            "buffs": [
                {"key": "1", "keycode": 49, "cooldown": 60, "enabled": True},
                {"key": "2", "keycode": 50, "cooldown": 60, "enabled": True},
                {"key": "3", "keycode": 51, "cooldown": 60, "enabled": True},
            ],
        })
        cast: list[int] = []
        blocked = {"value": False}

        def fake_use(vk):
            if blocked["value"]:
                return False
            cast.append(int(vk))
            return True

        clock = {"now": 100.0}
        fake_time = unittest.mock.Mock()
        fake_time.monotonic.side_effect = lambda: clock["now"]
        for key in (ctl.BUFF_CAST_RESERVED, ctl.LAST_ATTACK_CAST, ctl.LAST_BUFF_CAST):
            svc.ctx.extra.pop(key, None)
        svc.bot_running = True
        try:
            with unittest.mock.patch.object(svc.input, "use_skill", side_effect=fake_use), \
                 unittest.mock.patch.object(ctl, "time", fake_time):
                # First buff casts immediately; the others wait their turn
                # instead of all keys being sent within the same tick burst.
                svc.buff._tick()
                self.assertEqual(cast, [49])
                self.assertNotIn(ctl.BUFF_CAST_RESERVED, svc.ctx.extra)
                clock["now"] = 100.20
                svc.buff._tick()
                self.assertEqual(cast, [49])
                clock["now"] = 100.451
                svc.buff._tick()
                self.assertEqual(cast, [49, 50])
                clock["now"] = 100.902
                svc.buff._tick()
                self.assertEqual(cast, [49, 50, 51])
                # all three are on cooldown now
                clock["now"] = 130.0
                svc.buff._tick()
                self.assertEqual(cast, [49, 50, 51])
                # first buff due again after its cooldown (60s), one at a time
                clock["now"] = 160.1
                svc.buff._tick()
                self.assertEqual(cast, [49, 50, 51, 49])
                # combat yields while buff owns the casting slot / just cast
                svc.ctx.extra[ctl.BUFF_CAST_RESERVED] = True
                self.assertTrue(svc.combat._hold_cast_for_buff(clock["now"]))
                svc.ctx.extra.pop(ctl.BUFF_CAST_RESERVED, None)
                svc.ctx.extra[ctl.LAST_BUFF_CAST] = clock["now"]
                self.assertTrue(svc.combat._hold_cast_for_buff(clock["now"] + 0.1))
                self.assertFalse(svc.combat._hold_cast_for_buff(clock["now"] + 0.3))
                # buff waits for a short settle after an attack cast
                svc.ctx.extra[ctl.LAST_BUFF_CAST] = 0.0
                svc.buff.force_start_buff_thread()
                clock["now"] = 200.0
                svc.ctx.extra[ctl.LAST_ATTACK_CAST] = 199.95
                svc.buff._tick()
                self.assertEqual(cast[-1], 49)
                self.assertIn(ctl.BUFF_CAST_RESERVED, svc.ctx.extra)
                clock["now"] = 200.16
                svc.buff._tick()
                self.assertEqual(cast[-1], 49)
                self.assertNotIn(ctl.BUFF_CAST_RESERVED, svc.ctx.extra)
                # a rejected key press (blocked input) does not consume cooldown
                blocked["value"] = True
                clock["now"] = 201.0
                svc.buff._tick()
                self.assertEqual(cast[-1], 49)
                self.assertNotIn(ctl.BUFF_CAST_RESERVED, svc.ctx.extra)
                blocked["value"] = False
                clock["now"] = 201.1
                svc.buff._tick()
                self.assertEqual(cast[-1], 50)
                # editing the buff table clears timers so new buffs fire now
                self.assertTrue(svc.buff._last_cast)
                svc.apply_config("bot", {"buffs": [
                    {"key": "4", "keycode": 52, "cooldown": 60, "enabled": True},
                ]})
                self.assertEqual(svc.buff._last_cast, {})
                # F10 stop -> start must recast buffs right away (no carry-over
                # of the previous run's 60/180s cooldown timers)
                svc.stop_bot()
                svc.buff._last_cast = {0: 1.0, 1: 2.0}
                svc.buff._next_cast_at = 99999.0
                self.assertTrue(svc.start_bot())
                self.assertEqual(svc.buff._last_cast, {})
                self.assertEqual(svc.buff._next_cast_at, 0.0)
                clock["now"] = 300.0
                svc.buff._tick()
                self.assertEqual(cast[-1], 52)
        finally:
            svc.bot_running = False
            for key in (ctl.BUFF_CAST_RESERVED, ctl.LAST_ATTACK_CAST, ctl.LAST_BUFF_CAST):
                svc.ctx.extra.pop(key, None)
            svc.state.set_monsters([])

    def test_sequential_skill_strict_order(self) -> None:
        svc = self.svc
        base_skills = [
            {"key": "C", "keycode": 67, "cooldown": 1.0, "enabled": True},
            {"key": "X", "keycode": 88, "cooldown": 2.0, "enabled": True},
            {"key": "Z", "keycode": 90, "cooldown": 2.0, "enabled": True},
            {"key": "N", "keycode": 78, "cooldown": 1.0, "enabled": True},
        ]
        svc.apply_config("bot", {"bot": {"sequential_skill": True}, "skills": base_skills})
        combat = svc.combat
        combat._skill_index = 0
        combat._skill_ready_at.clear()
        c_cd = combat._skill_cooldown(base_skills[0])
        x_cd = combat._skill_cooldown(base_skills[1])
        z_cd = combat._skill_cooldown(base_skills[2])
        n_cd = combat._skill_cooldown(base_skills[3])
        # 3.5x faster than the configured cooldown
        self.assertAlmostEqual(c_cd, 1.0 / 3.5)
        self.assertAlmostEqual(x_cd, 2.0 / 3.5)
        t = 100.0
        self.assertEqual(combat._choose_skill(t), 67)          # C
        t_c = t
        t_x = t + 0.001
        self.assertEqual(combat._choose_skill(t_x), 88)        # X
        t_z = t + 0.002
        self.assertEqual(combat._choose_skill(t_z), 90)        # Z
        t_n = t + 0.003
        self.assertEqual(combat._choose_skill(t_n), 78)        # N
        # Next is C: wait until its sped-up cooldown, do not skip ahead.
        self.assertIsNone(combat._choose_skill(t_c + c_cd - 0.001))
        self.assertEqual(combat._choose_skill(t_c + c_cd), 67)  # C
        # X was used at t_x (ready t_x + x_cd) -> wait, do not skip to Z.
        self.assertIsNone(combat._choose_skill(t_x + x_cd - 0.001))
        self.assertEqual(combat._choose_skill(t_x + x_cd), 88)  # X
        # Z ready at t_z + z_cd (already due by now), N ready at t_n + n_cd
        self.assertEqual(combat._choose_skill(t_x + x_cd + 0.001), 90)  # Z
        self.assertEqual(combat._choose_skill(t_x + x_cd + 0.002), 78)  # N
        # Disabled skills are skipped while keeping the enabled order.
        skills2 = [dict(s) for s in base_skills]
        skills2[1]["enabled"] = False  # disable X
        svc.apply_config("bot", {"skills": skills2})
        combat._skill_index = 0
        combat._skill_ready_at.clear()
        t2 = 200.0
        self.assertEqual(combat._choose_skill(t2), 67)         # C
        self.assertEqual(combat._choose_skill(t2 + 0.01), 90)  # Z (X skipped)
        self.assertEqual(combat._choose_skill(t2 + 0.02), 78)  # N
        self.assertIsNone(combat._choose_skill(t2 + 0.03))     # wait C

    def test_stop_bot_stops_everything(self) -> None:
        svc = self.svc
        svc.bot_running = True
        svc.state.update_player(state_name="Attacking", is_moving=True, target_id=9)
        svc.ctx.extra["patrol_active"] = True
        svc.patrol._active = True
        svc.shopping.trigger_now()
        svc.item_management.trigger_now()
        svc.quest.trigger_now()
        svc.captcha.on_captcha_packet()
        svc.auto_login._trigger.set()
        svc.party.enqueue_invite("Alice")
        svc.fill_cashshop.trigger_fill("hp")
        svc.revive_pet.trigger_now()
        svc.combat._move_dir = 1
        svc.input.key_down(0x26)
        svc.input.key_down(0x43)
        svc.input._pending_releases.append((time.monotonic() + 5.0, 0x58))

        self.assertTrue(svc.stop_bot())
        self.assertFalse(svc.bot_running)
        p = svc.state.get().player
        self.assertEqual(p.state_name, "Idle")
        self.assertFalse(p.is_moving)
        self.assertEqual(p.target_id, 0)
        coord = svc.coordinator.snapshot()
        self.assertEqual(coord["current_priority"], 999)
        self.assertEqual(coord["current_priority_name"], "Idle")
        for key in ("critical_mode", "item_management_active", "quick_quest_active",
                    "captcha_pending", "captcha_inputting", "chat_sending"):
            self.assertFalse(coord[key], key)
        self.assertFalse(svc.ctx.extra["patrol_active"])
        self.assertFalse(svc.patrol.snapshot()["active"])
        self.assertEqual(svc.combat._move_dir, 0)
        self.assertEqual(svc.input._pressed, set())
        self.assertEqual(svc.input._pending_releases, [])
        self.assertEqual(svc.lockmap.snapshot()["returning"], False)
        # every pending/in-progress feature workload is cancelled
        self.assertTrue(svc.item_management._cancel.is_set())
        self.assertFalse(svc.item_management._force.is_set())
        self.assertTrue(svc.shopping._stop_requested)
        self.assertFalse(svc.shopping._force.is_set())
        self.assertTrue(svc.quest._cancel.is_set())
        self.assertFalse(svc.quest._force)
        self.assertTrue(svc.captcha._cancel.is_set())
        self.assertFalse(svc.captcha._pending.is_set())
        self.assertTrue(svc.auto_login._cancel.is_set())
        self.assertFalse(svc.auto_login._trigger.is_set())
        self.assertEqual(len(svc.party._invite_queue), 0)
        self.assertEqual(len(svc.fill_cashshop._force), 0)
        self.assertFalse(svc.revive_pet._pending.is_set())
        self.assertTrue(svc.item_management._abort_if_critical())
        self.assertTrue(svc.quest._aborted())
        self.assertTrue(svc.shopping._aborted())
        self.assertTrue(svc.captcha._aborted())
        # starting again resets the cancel flags
        self.assertTrue(svc.start_bot())
        try:
            self.assertFalse(svc.quest._cancel.is_set())
            self.assertFalse(svc.shopping._stop_requested)
            self.assertFalse(svc.captcha._cancel.is_set())
            self.assertFalse(svc.item_management._cancel.is_set())
            self.assertFalse(svc.auto_login._cancel.is_set())
        finally:
            svc.stop_bot()

    def test_normal_attack_toggle_and_no_jump(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"skills": []})  # no skills -> only basic attack possible
        svc.state.update_player(x=100.0, y=100.0, hp=100, max_hp=100, mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=8, name="QuỷLửaVương", hp=0, max_hp=0, x=250.0, y=100.0,
                        alive=True, monster_type=11619, slot=8)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            # default: normal attack disabled -> no attack while waiting for cooldown
            svc.input.actions.clear()
            svc.combat._last_attack = 0.0
            svc.combat._skill_ready_at.clear()
            before = svc.combat.executed_count
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(32, keys)
            self.assertEqual(svc.combat.executed_count, before)
            # enable normal attack -> presses Space (32)
            svc.apply_config("bot", {"bot": {"enable_normal_attack": True}})
            svc.input.actions.clear()
            svc.combat._last_attack = 0.0
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(32, keys)
            # default: no jumping; target higher -> only move right (no jump key 17)
            svc.apply_config("bot", {"bot": {"enable_jump": False}})
            m2 = MonsterInfo(id=9, name="NgạQuỷ", hp=0, max_hp=0, x=250.0, y=0.0,
                             alive=True, monster_type=11369, slot=9)
            svc.state.set_monsters([m2])
            svc.combat._stop()
            svc.input.release_all_keys()
            svc.combat._move_dir = 0
            svc.input.actions.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)   # VK_RIGHT
            self.assertNotIn(0x26, keys)  # no jump (VK_UP)
            self.assertNotIn(17, keys)    # no high-jump modifier (VK_CONTROL)
            svc.combat._stop()
        finally:
            svc.bot_running = False
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_heal_selection_thresholds(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"heal": {
            "hp_heal1_enabled": True, "hp_heal1_keycode": 33, "hp_heal1_trigger": 50,
            "hp_heal2_enabled": False, "hp_heal2_keycode": 36, "hp_heal2_trigger": 50,
            "mp_heal1_enabled": True, "mp_heal1_keycode": 34, "mp_heal1_trigger": 10,
            "mp_heal2_enabled": True, "mp_heal2_keycode": 35, "mp_heal2_trigger": 50,
        }})
        svc.state.update_player(hp=1000, max_hp=1000, mp=50, max_mp=1000)  # MP 5%
        svc.input.actions.clear()
        svc.bot_running = True
        try:
            svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [34])
            # at 40% only heal2 (trigger 50) is eligible -> key 35
            svc.heal._last_press.clear()
            svc.state.update_player(mp=400)
            svc.input.actions.clear()
            svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [35])
            # heal2 with keycode 0 must be ignored so heal1 (10%) still fires
            svc.apply_config("bot", {"heal": {"mp_heal2_keycode": 0}})
            svc.heal._last_press.clear()
            svc.state.update_player(mp=50)
            svc.input.actions.clear()
            svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [34])
            # no heal above threshold
            svc.state.update_player(mp=500)
            svc.heal._last_press.clear()
            svc.input.actions.clear()
            svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [])
            # MP Heal 3 (third mana heal slot): trigger 20%, key 36
            svc.apply_config("bot", {"heal": {
                "mp_heal1_enabled": True, "mp_heal1_keycode": 34, "mp_heal1_trigger": 10,
                "mp_heal2_enabled": True, "mp_heal2_keycode": 35, "mp_heal2_trigger": 50,
                "mp_heal3_enabled": True, "mp_heal3_keycode": 36, "mp_heal3_trigger": 20,
            }})
            svc.state.update_player(mp=150)  # 15%: heal3 (20) beats heal2 (50)
            svc.heal._last_press.clear()
            svc.input.actions.clear()
            svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [36])
            # equal triggers: higher-numbered slot wins (heal3 > heal2 > heal1)
            svc.apply_config("bot", {"heal": {
                "mp_heal1_trigger": 50, "mp_heal2_trigger": 50, "mp_heal3_trigger": 50,
            }})
            svc.state.update_player(mp=400)
            svc.heal._last_press.clear()
            svc.input.actions.clear()
            svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [36])
        finally:
            svc.bot_running = False

    def test_hp_heal3_return_slot_priority_and_once_per_session(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"heal": {
            "hp_heal1_enabled": True, "hp_heal1_keycode": 33, "hp_heal1_trigger": 75,
            "hp_heal2_enabled": True, "hp_heal2_keycode": 36, "hp_heal2_trigger": 50,
            "hp_heal3_enabled": True, "hp_heal3_keycode": 37, "hp_heal3_trigger": 25,
            "mp_heal1_enabled": False, "mp_heal2_enabled": False, "mp_heal3_enabled": False,
        }})
        svc.bot_running = True
        try:
            svc.heal.reset_state()
            # HP 20%: Return (HP Heal 3) wins over all regular HP heals.
            svc.state.update_player(hp=200, max_hp=1000, mp=1000, max_mp=1000)
            svc.input.actions.clear(); svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [37])
            # Return is pressed only once per bot session; while HP stays low
            # the regular HP slots take over (HP2 trigger 50 beats HP1 75).
            svc.heal._last_press.clear(); svc.input.actions.clear(); svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [36])
            # Highest priority regardless of trigger: even with trigger 75 (>
            # HP2 50), Return fires first once.
            svc.apply_config("bot", {"heal": {
                "hp_heal1_trigger": 75, "hp_heal2_trigger": 50, "hp_heal3_trigger": 75,
            }})
            svc.state.update_player(hp=400)
            svc.heal.reset_state(); svc.input.actions.clear(); svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [37])
            # Next tick falls back to HP2.
            svc.heal._last_press.clear(); svc.input.actions.clear(); svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [36])
            # Equal triggers: higher-numbered slot wins (HP3 > HP2 > HP1).
            svc.apply_config("bot", {"heal": {
                "hp_heal1_trigger": 50, "hp_heal2_trigger": 50, "hp_heal3_trigger": 50,
            }})
            svc.heal.reset_state(); svc.input.actions.clear(); svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [37])
            # Disabled HP3 falls back to HP2.
            svc.apply_config("bot", {"heal": {"hp_heal3_enabled": False}})
            svc.heal.reset_state(); svc.input.actions.clear(); svc.heal._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [36])
            # Start bot clears the one-shot Return state for the new session.
            svc.heal._return_used = True
            svc.stop_bot()
            self.assertTrue(svc.start_bot())
            self.assertFalse(svc.heal._return_used)
        finally:
            svc.stop_bot()
            svc.bot_running = False

    def test_keep_distance_used_only_outside_area_and_hold_casts_6s(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 60, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        svc.state.set_monsters([])
        # Outside the working area on the right: must face RIGHT (outward,
        # opposite of the leftward direction back into the area) and cast
        # the keep-distance skill immediately.
        svc.state.update_player(x=560.0, y=300.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=-1)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_index = 0; svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            t0 = time.monotonic()
            svc.combat._tick()
            p = svc.state.get().player
            self.assertEqual(p.state_name, "Returning To Area")
            self.assertEqual(p.direction, 1)  # faces right/outward to return left
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)  # facing tap right
            self.assertIn(75, downs)    # keep-distance skill used to return
            self.assertNotIn(67, downs)  # no normal attack skill while outside
            self.assertLess(downs.index(0x27), downs.index(75))
            self.assertEqual(svc.combat._move_dir, 0)  # stays still, no walking
            hold = svc.combat._keep_distance_until - t0
            self.assertGreater(hold, 5.0)
            self.assertLessEqual(hold, 6.5)
            # Still outside during the post-cast grace window: wait facing
            # outward, no skills.
            svc.combat._keep_distance_ready_at = time.monotonic() + 100.0
            svc.combat._kd_return_wait_until = time.monotonic() + 100.0
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(75, downs)
            self.assertNotIn(67, downs)
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            self.assertEqual(svc.combat._move_dir, 0)
            # The skill moved the character 10px (still outside) -> it counts
            # as working; with countdown at 0 cast it again immediately.
            svc.state.update_player(x=550.0, y=300.0)
            svc.combat._kd_return_wait_until = 0.0
            svc.combat._keep_distance_ready_at = 0.0
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertNotIn(67, downs)
            # Assume the skill carried the character back inside: the 6s hold
            # casts attack skills without moving.
            m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=340.0, y=250.0,
                            alive=True, monster_type=11369, slot=1)
            svc.state.set_monsters([m])
            svc.state.update_player(x=300.0, y=250.0, direction=1)
            svc.combat._clear_target_lock()
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            self.assertIn(67, downs)
            self.assertNotIn(0x25, downs)
            self.assertNotIn(0x27, downs)
            # Even if the monster moves out of range: keep casting, no walking.
            svc.state.set_monsters([MonsterInfo(id=2, name="far", hp=0, max_hp=0,
                                                x=480.0, y=300.0, alive=True,
                                                monster_type=11369, slot=2)])
            svc.combat._clear_target_lock()
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(67, downs)
            self.assertNotIn(0x25, downs)
            self.assertNotIn(0x27, downs)
            # Hold finished and cooldown ready: keep-distance is NOT used
            # inside the working area; normal attack skill is cast instead.
            svc.combat._keep_distance_until = time.monotonic() - 0.1
            svc.combat._keep_distance_ready_at = 0.0
            svc.combat._last_attack = 0.0
            svc.state.set_monsters([m])
            svc.combat._clear_target_lock()
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(75, downs)
            self.assertIn(67, downs)
            # "away" facing still applies to the 6s hold attack skill casts.
            svc.apply_config("bot", {"bot": {"keep_distance_facing": "away"}})
            svc.combat._keep_distance_until = time.monotonic() + 5.0
            svc.state.update_player(direction=1)
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)  # faces away from monster on the right
            self.assertIn(67, downs)
            self.assertLess(downs.index(0x25), downs.index(67))
            self.assertEqual(svc.state.get().player.direction, -1)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_keep_distance_fallback_walks_back_and_attacks_when_skill_stuck(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=460.0, y=300.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.state.update_player(x=560.0, y=300.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear(); svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            # Grace expired, character did not move: the keep-distance skill
            # is marked ineffective -> fallback to walking into the area.
            svc.combat._kd_return_wait_until = time.monotonic() - 0.1
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)      # walks left into the area
            self.assertIn(67, downs)        # casts attack skill while walking back
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            self.assertGreater(svc.combat._kd_return_suppressed_until,
                               time.monotonic())
            # Inside the area boundary but not yet at the centre point:
            # keeps walking + casting attack skills toward the centre.
            svc.state.update_player(x=480.0, y=300.0, direction=1)
            svc.combat._clear_target_lock(); svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)  # keeps walking left toward centre
            self.assertIn(67, downs)    # still casting attack skill while moving
            # Reached the working-area centre (initial point): attack normally.
            svc.state.update_player(x=300.0, y=250.0, direction=1)
            svc.state.set_monsters([MonsterInfo(id=2, name="mob2", hp=0, max_hp=0,
                                                x=340.0, y=250.0, alive=True,
                                                monster_type=11369, slot=2)])
            svc.combat._clear_target_lock(); svc.combat._stop()
            svc.combat._skill_ready_at.clear(); svc.combat._last_attack = 0.0
            svc.ctx.extra.pop("last_buff_cast", None)
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(67, downs)
            self.assertNotIn(75, downs)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_keep_distance_not_cast_same_tick_as_buff(self) -> None:
        from app.game.state import MonsterInfo
        from app.game.controllers import LAST_BUFF_CAST
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_buff": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=200.0, y=100.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.state.update_player(x=560.0, y=300.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear(); svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            # Simulate "last buff just cast": keep-distance key must wait for
            # the post-buff settle delay instead of being sent in same tick.
            svc.ctx.extra[LAST_BUFF_CAST] = time.monotonic()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(75, downs)
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            self.assertEqual(svc.combat._move_dir, 0)
            # After settle delay: skill is cast cleanly.
            svc.ctx.extra[LAST_BUFF_CAST] = time.monotonic() - 1.0
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertNotIn(67, downs)
            self.assertEqual(svc.state.get().player.direction, 1)
        finally:
            svc.bot_running = False
            svc.ctx.extra.pop(LAST_BUFF_CAST, None)
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_skill_queue_cycles_zxcvb_order_and_interleaves_keep_distance(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_fury": False,
            "enable_jump": False, "enable_normal_attack": False,
            "backing_away": False, "lazy_mode": False,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [
            {"key": "C", "keycode": 67, "cooldown": 1, "enabled": True},
            {"key": "X", "keycode": 88, "cooldown": 1, "enabled": True},
            {"key": "Z", "keycode": 90, "cooldown": 1, "enabled": True},
            {"key": "V", "keycode": 86, "cooldown": 1, "enabled": True},
            {"key": "B", "keycode": 66, "cooldown": 1, "enabled": True},
        ]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=350.0, y=300.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.state.update_player(x=300.0, y=300.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat.reset_keep_distance()
            # Queue cycles attack skills in exact zxcvb order.
            cast: list[int] = []
            for _ in range(5):
                svc.input.actions.clear()
                svc.combat._tick()
                downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
                for vk in downs:
                    if vk in (90, 88, 67, 86, 66):
                        cast.append(vk)
            self.assertEqual(cast, [90, 88, 67, 86, 66])  # Z X C V B
            # Restart the queue cycle and cast Z first (min_range=10 so not close).
            svc.combat._skill_index = 0
            svc.combat._skill_ready_at.clear()
            svc.combat._keep_distance_ready_at = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()  # Z
            z_down = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(90, z_down)
            # Near monster (dist 50 < min_range 100): next queued action is
            # keep-distance N facing into the monster, before continuing zxcvb.
            svc.apply_config("bot", {"bot": {"min_range": 100}})
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertNotIn(88, downs)  # N inserted before next attack skill X
            self.assertNotIn(67, downs)
            # Hold phase continues the attack queue with the next key X (88).
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(88, downs)
            self.assertNotIn(75, downs)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_map_corner_x30_face_outward_then_keep_distance(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)  # width 16*32=512
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_fury": False,
            "enable_jump": False, "enable_normal_attack": False,
            "backing_away": False, "lazy_mode": False,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        svc.state.set_monsters([])
        svc.bot_running = True
        try:
            # Left map corner X <= 30: face LEFT (outward from working area),
            # then queue N next.
            svc.state.update_player(x=25.0, y=100.0, hp=1000, max_hp=1000,
                                    mp=1000, max_mp=1000, direction=1)
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [0x25])  # LEFT face first
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)         # then keep-distance N
            self.assertNotIn(67, downs)
            self.assertEqual(svc.state.get().player.direction, -1)
            # Right map corner X >= 512-30 = 482: face RIGHT then N.
            svc.state.update_player(x=500.0, y=100.0, direction=-1)
            svc.combat.reset_keep_distance()
            svc.combat._clear_target_lock()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [0x27])  # RIGHT face first
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertNotIn(67, downs)
            self.assertEqual(svc.state.get().player.direction, 1)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_skill_queue_wall_left_right_face_then_keep_distance(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_fury": False,
            "enable_jump": False, "enable_normal_attack": False,
            "backing_away": False, "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=150.0, y=100.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            # Left wall inside the working area: queue = LEFT face + N.
            svc.state.update_player(x=105.0, y=100.0, hp=1000, max_hp=1000,
                                    mp=1000, max_mp=1000, direction=1)
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [0x25])  # first queued action: LEFT face
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)         # next queued action: N
            self.assertNotIn(67, downs)      # attack skill waits in queue order
            self.assertEqual(svc.state.get().player.direction, -1)
            # Right wall: queue = RIGHT face + N (monster also in range).
            svc.state.set_monsters([MonsterInfo(id=2, name="mob2", hp=0, max_hp=0,
                                                x=450.0, y=100.0, alive=True,
                                                monster_type=11369, slot=2)])
            svc.state.update_player(x=495.0, y=100.0, direction=-1)
            svc.combat.reset_keep_distance()
            svc.combat._clear_target_lock()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [0x27])  # RIGHT face first
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)         # then N
            self.assertNotIn(67, downs)
            self.assertEqual(svc.state.get().player.direction, 1)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_keep_distance_queue_idempotent_and_move_while_casting(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_fury": False,
            "enable_jump": False, "enable_normal_attack": False,
            "backing_away": False, "lazy_mode": False,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=350.0, y=300.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.state.update_player(x=300.0, y=300.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat.reset_keep_distance()
            now = time.monotonic()
            p = svc.state.get().player
            bot = svc.config.bot.bot
            # Idempotency: repeated enqueue attempts only add ONE keep N.
            self.assertTrue(svc.combat._enqueue_keep_distance_actions(
                now, p, bot, m, None, 50.0, 50.0))
            self.assertTrue(svc.combat._enqueue_keep_distance_actions(
                now, p, bot, m, None, 50.0, 50.0))
            keeps = [a for a in svc.combat._skill_queue if a and a[0] == "keep"]
            self.assertEqual(len(keeps), 1)
            # Move + cast together: movement key held right stays pressed
            # through keep-distance N and queued attack skill casting.
            svc.combat._skill_queue.clear()
            svc.input.key_down(0x27)
            svc.combat._move_dir = 1
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertTrue(svc.input.is_pressed(0x27))
            self.assertFalse(any(a["action"] == "key_up" and a.get("vk") == 0x27
                                 for a in svc.input.actions))
            # Hold phase also keeps movement and casts queued attack skill.
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(67, downs)
            self.assertTrue(svc.input.is_pressed(0x27))
            self.assertFalse(any(a["action"] == "key_up" and a.get("vk") == 0x27
                                 for a in svc.input.actions))
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_corner_keep_distance_returns_to_f10_start_while_casting(self) -> None:
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)  # width 16*32=512
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_fury": False,
            "enable_jump": False, "enable_normal_attack": False,
            "backing_away": False, "lazy_mode": False,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        svc.state.set_monsters([])
        svc.bot_running = True
        try:
            svc.state.update_player(x=500.0, y=100.0, hp=1000, max_hp=1000,
                                    mp=1000, max_mp=1000, direction=-1)
            svc.combat.set_start_position(svc.state.get().map_key, 250.0, 100.0)
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_index = 0; svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()  # face right (outward)
            svc.input.actions.clear()
            svc.combat._tick()  # cast keep-distance N
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertTrue(svc.combat._corner_return_active)
            # Right corner -> move LEFT toward the F10 Start (250,100) while
            # casting attack skills every tick.
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)
            self.assertIn(67, downs)
            self.assertEqual(svc.combat._move_dir, -1)
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            # Reaches the initial F10 position -> stops returning and resumes
            # normal combat (no lingering corner-return movement).
            svc.state.update_player(x=240.0, y=100.0)
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertFalse(svc.combat._corner_return_active)
            self.assertEqual(svc.combat._move_dir, 0)
            # Left map corner -> move RIGHT toward the F10 Start.
            svc.state.update_player(x=25.0, y=100.0, direction=1)
            svc.combat.set_start_position(svc.state.get().map_key, 250.0, 100.0)
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_index = 0; svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()  # face left (outward)
            svc.input.actions.clear()
            svc.combat._tick()  # cast keep-distance N
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertTrue(svc.combat._corner_return_active)
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)
            self.assertIn(67, downs)
            self.assertEqual(svc.combat._move_dir, 1)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_dead_corner_escape_runs_to_start_while_casting(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        svc.state.set_monsters([])
        svc.state.update_player(x=105.0, y=100.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        svc.combat.set_start_position(svc.state.get().map_key, 300.0, 100.0)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_index = 0; svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            # Dead corner: commanded to move right but stuck >1s -> face left
            # outward and use keep-distance N.
            svc.combat._move_dir = 1
            svc.combat._escape_watch_pos = (105.0, 100.0)
            svc.combat._escape_watch_since = time.monotonic() - 2.0
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)
            self.assertIn(75, downs)
            self.assertTrue(svc.combat._corner_return_active)
            # Then walk right toward F10 Start (300,100) while casting skill C.
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)
            self.assertIn(67, downs)
            self.assertEqual(svc.combat._move_dir, 1)
            svc.state.update_player(x=310.0, y=100.0)
            svc.combat._tick()
            self.assertFalse(svc.combat._corner_return_active)
            self.assertEqual(svc.combat._move_dir, 0)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._reset_escape_watch()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_keep_distance_independent_escape_priority_in_dead_corner(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=150.0, y=100.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.state.update_player(x=105.0, y=100.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_index = 0
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            # Movement commanded for >1s with no position change (dead corner
            # at left edge, trying to move right) -> keep-distance escapes
            # first, independently of attack skills.
            svc.combat._move_dir = 1
            svc.combat._escape_watch_pos = (105.0, 100.0)
            svc.combat._escape_watch_since = time.monotonic() - 2.0
            svc.input.actions.clear()
            with unittest.mock.patch.object(svc.input, "use_skill",
                                            side_effect=AssertionError(
                                                "attack skill must not be used")):
                svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)  # left corner -> face left (outward)
            self.assertIn(75, downs)    # keep-distance skill used
            self.assertNotIn(67, downs)  # attack skill not used this tick
            self.assertLess(downs.index(0x25), downs.index(75))
            self.assertEqual(svc.state.get().player.direction, -1)
            # Attack skill rotation/cooldowns were NOT touched.
            self.assertEqual(svc.combat._skill_ready_at, {})
            self.assertEqual(svc.combat._skill_index, 0)
            self.assertGreater(svc.combat._keep_distance_until, time.monotonic())
            # Right corner symmetric: face right (outward).
            svc.state.update_player(x=495.0, y=100.0, direction=-1)
            svc.combat.reset_keep_distance()
            svc.combat._clear_target_lock()
            svc.combat._move_dir = -1
            svc.combat._escape_watch_pos = (495.0, 100.0)
            svc.combat._escape_watch_since = time.monotonic() - 2.0
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)  # right corner -> face right (outward)
            self.assertIn(75, downs)
            self.assertLess(downs.index(0x27), downs.index(75))
            self.assertEqual(svc.state.get().player.direction, 1)
            # Normal progress resets the escape watch (no skill cast).
            svc.combat.reset_keep_distance()
            svc.combat._escape_watch_pos = (480.0, 100.0)
            svc.combat._escape_watch_since = time.monotonic() - 2.0
            svc.combat._move_dir = 1
            p = svc.state.get().player
            self.assertFalse(svc.combat._try_keep_distance_escape(
                time.monotonic(), p, svc.config.bot.bot, None))
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._reset_escape_watch()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_keep_distance_return_resumes_skills_once_inside_area(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=9, name="mob", hp=0, max_hp=0, x=200.0, y=100.0,
                        alive=True, monster_type=11369, slot=9)
        svc.state.set_monsters([m])
        svc.state.update_player(x=50.0, y=100.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        svc.combat.set_start_position("", 300.0, 250.0)
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._reset_return_watch()
            svc.combat._skill_ready_at.clear(); svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(75, downs)
            self.assertNotIn(67, downs)
            # The return skill carries the character inside the area (not at
            # the saved Start point): next tick must resume attack skills.
            svc.state.update_player(x=150.0, y=100.0, direction=-1)
            svc.combat._last_attack = 0.0
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(67, downs)
            self.assertNotIn(75, downs)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_keep_distance_returns_from_left_and_right_outside_area(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "enable_normal_attack": False, "backing_away": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
            "keep_distance_enabled": True,
            "keep_distance_keycode": 75,
            "keep_distance_cooldown": 10,
            "keep_distance_hold": 6,
            "keep_distance_facing": "toward",
        }, "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}]})
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=150.0, y=100.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            # Outside LEFT: need move right -> face LEFT (outward) then cast.
            svc.state.update_player(x=50.0, y=100.0, hp=100, max_hp=100,
                                    mp=100, max_mp=100, direction=1)
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.combat._skill_ready_at.clear(); svc.combat._last_attack = 0.0
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, downs)  # faces left (outward)
            self.assertIn(75, downs)
            self.assertNotIn(67, downs)
            self.assertLess(downs.index(0x25), downs.index(75))
            self.assertEqual(svc.state.get().player.direction, -1)
            self.assertEqual(svc.combat._move_dir, 0)
            # Outside RIGHT: need move left -> face RIGHT (outward) then cast.
            svc.state.update_player(x=550.0, y=100.0, direction=-1)
            svc.combat.reset_keep_distance()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)  # faces right (outward)
            self.assertIn(75, downs)
            self.assertNotIn(67, downs)
            self.assertLess(downs.index(0x27), downs.index(75))
            self.assertEqual(svc.state.get().player.direction, 1)
            self.assertEqual(svc.combat._move_dir, 0)
            # Once back at the area centre (initial point): keep-distance is
            # NOT auto-cast inside the area; normal attack skill works.
            svc.state.set_monsters([MonsterInfo(id=2, name="mob2", hp=0, max_hp=0,
                                                x=340.0, y=250.0, alive=True,
                                                monster_type=11369, slot=2)])
            svc.state.update_player(x=300.0, y=250.0, direction=1)
            svc.combat._clear_target_lock()
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            self.assertIn(67, downs)
            self.assertNotIn(75, downs)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat.reset_keep_distance()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_startup_order_auto_chat_then_buff_then_area_then_skills(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {
            "bot": {
                "auto_attack": True, "auto_buff": True,
                "enable_jump": False, "enable_normal_attack": False,
                "lazy_mode": False, "backing_away": False,
                "working_min_x": 100, "working_min_y": 0,
                "working_max_x": 500, "working_max_y": 500,
                "attack_range": 200, "min_range": 10, "monster_filter": 0,
                "keep_distance_enabled": False,
                "enable_fast_key": False,
            },
            "buffs": [
                {"key": "1", "keycode": 49, "cooldown": 180, "enabled": True},
                {"key": "2", "keycode": 50, "cooldown": 180, "enabled": True},
            ],
            "chat": {
                "chat_enabled": True,
                "messages": [{"enabled": True, "message": "hello", "delay": 60,
                              "repeat": True, "is_party_request": False}],
            },
            "skills": [{"key": "C", "keycode": 67, "cooldown": 1, "enabled": True}],
        })
        m = MonsterInfo(id=1, name="mob", hp=0, max_hp=0, x=200.0, y=100.0,
                        alive=True, monster_type=11369, slot=1)
        svc.state.set_monsters([m])
        svc.state.update_player(x=50.0, y=100.0, hp=1000, max_hp=1000,
                                mp=1000, max_mp=1000, direction=1)
        self.assertTrue(svc.start_bot())
        try:
            self.assertEqual(svc.ctx.extra.get("startup"),
                             {"chat": True, "buff": True})
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.input.actions.clear()
            # 1) Auto chat pending: combat waits and buff does not cast.
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Waiting For Auto Chat")
            self.assertFalse(any(a["action"] == "key_down" for a in svc.input.actions))
            svc.buff._tick()
            self.assertFalse(any(a["action"] == "key_down" for a in svc.input.actions))
            self.assertTrue(svc.ctx.extra["startup"]["chat"])
            # 2) Auto chat sends first -> chat gate clears.
            svc.input.actions.clear()
            svc.chat._tick()
            sent = [a["text"] for a in svc.input.actions if a["action"] == "send_chat"]
            self.assertEqual(sent, ["hello"])
            self.assertFalse(svc.ctx.extra["startup"]["chat"])
            # 3) Combat still waits while buffs are pending.
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Waiting For Buff")
            self.assertFalse(any(a["action"] == "key_down" for a in svc.input.actions))
            svc.input.actions.clear()
            svc.buff._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(49, keys)
            self.assertTrue(svc.ctx.extra["startup"]["buff"])
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Waiting For Buff")
            svc.buff._next_cast_at = 0.0
            svc.input.actions.clear()
            svc.buff._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(50, keys)
            self.assertFalse(svc.ctx.extra["startup"]["buff"])
            # 4) Chat+buff done (post-buff settle elapsed): return into the
            # working area while casting attack skills simultaneously.
            svc.ctx.extra.pop("last_buff_cast", None)
            svc.combat._clear_nav(); svc.combat._stop(); svc.combat._reset_return_watch()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)  # walks right into the area
            self.assertIn(67, keys)    # and casts attack skill while moving
            # 5) Reached working-area centre -> attack skills cast.
            svc.state.set_monsters([MonsterInfo(id=2, name="mob2", hp=0, max_hp=0,
                                                x=340.0, y=250.0, alive=True,
                                                monster_type=11369, slot=2)])
            svc.state.update_player(x=300.0, y=250.0, direction=1)
            svc.combat._clear_target_lock(); svc.combat._stop()
            svc.combat._skill_ready_at.clear(); svc.combat._last_attack = 0.0
            # Allow the short post-buff settle delay to elapse.
            svc.ctx.extra.pop("last_buff_cast", None)
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(67, keys)
        finally:
            svc.stop_bot()
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_auto_chat_sends_enabled_templates_and_repeats(self) -> None:
        from app.game.state import PartyMember
        svc = self.svc
        svc.apply_config("bot", {"chat": {
            "chat_enabled": True,
            "messages": [
                {"enabled": True, "message": "hello", "delay": 30,
                 "repeat": False, "is_party_request": False},
                {"enabled": True, "message": "pt", "delay": 5,
                 "repeat": True, "is_party_request": True},
            ],
        }})
        svc.state.update_player(hp=1000, max_hp=1000, mp=1000, max_mp=1000, dead=False)
        svc.bot_running = True
        try:
            svc.chat.reset_state()
            svc.chat._queue.clear()
            svc.input.actions.clear()
            svc.chat._tick()
            sent = [a["text"] for a in svc.input.actions if a["action"] == "send_chat"]
            self.assertEqual(sent, ["hello"])  # first enabled template sent immediately
            svc.input.actions.clear()
            svc.chat._tick()
            sent = [a["text"] for a in svc.input.actions if a["action"] == "send_chat"]
            self.assertEqual(sent, ["pt"])
            # repeat waits for delay (not sent again immediately)
            svc.input.actions.clear()
            svc.chat._tick()
            self.assertEqual([a["text"] for a in svc.input.actions
                              if a["action"] == "send_chat"], [])
            # party-only template is skipped while already in a party
            svc.chat._auto[1]["next"] = 0.0
            svc.state.add_party_member(PartyMember(session_id=999, name="Alice"))
            svc.input.actions.clear()
            svc.chat._tick()
            self.assertEqual([a["text"] for a in svc.input.actions
                              if a["action"] == "send_chat"], [])
            # once out of party it sends again
            svc.state.clear_party()
            svc.chat._auto[1]["next"] = 0.0
            svc.input.actions.clear()
            svc.chat._tick()
            self.assertEqual([a["text"] for a in svc.input.actions
                              if a["action"] == "send_chat"], ["pt"])
            # master switch off: nothing auto-sent
            svc.apply_config("bot", {"chat": {"chat_enabled": False}})
            svc.chat.reset_state()
            svc.input.actions.clear()
            svc.chat._tick()
            self.assertEqual([a["text"] for a in svc.input.actions
                              if a["action"] == "send_chat"], [])
        finally:
            svc.bot_running = False
            svc.state.clear_party()
            svc.chat.reset_state()

    def test_auto_chat_repeat_pauses_combat_and_clears_skill_queue(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"chat": {
            "chat_enabled": True,
            "messages": [{"enabled": True, "message": "hello", "delay": 5,
                          "repeat": True, "is_party_request": False}],
        }})
        svc.state.update_player(hp=1000, max_hp=1000, mp=1000, max_mp=1000, dead=False)
        svc.bot_running = True
        try:
            svc.chat.reset_state()
            svc.chat._queue.clear()
            svc.combat._skill_queue = [("skill", 0)]
            svc.combat._manual_queue.append(("move", 1))
            svc.input.actions.clear()
            svc.chat._tick()
            self.assertEqual(svc.combat._skill_queue, [])
            self.assertEqual(list(svc.combat._manual_queue), [])
            sent = [a["text"] for a in svc.input.actions if a["action"] == "send_chat"]
            self.assertEqual(sent, ["hello"])
            self.assertFalse(svc.coordinator.is_chat_sending())
            self.assertFalse(svc.input.is_chat_exclusive())
            # repeat after delay also works and pauses skills again
            svc.chat._auto[0]["next"] = 0.0
            svc.combat._skill_queue = [("skill", 0)]
            svc.input.actions.clear()
            svc.chat._tick()
            self.assertEqual(svc.combat._skill_queue, [])
            self.assertEqual([a["text"] for a in svc.input.actions
                              if a["action"] == "send_chat"], ["hello"])
        finally:
            svc.bot_running = False
            svc.chat.reset_state()
            svc.combat._skill_queue.clear()
            svc.combat._manual_queue.clear()

    def test_input_chat_exclusive_blocks_skills_and_movement(self) -> None:
        inp = self.svc.input
        inp.actions.clear()
        self.assertTrue(inp.key_down(0x25))
        inp.actions.clear()
        inp.begin_chat_exclusive()
        try:
            self.assertTrue(inp.is_chat_exclusive())
            self.assertFalse(inp.key_down(0x27))
            self.assertFalse(inp.key_press(0x5A))
            self.assertFalse(inp.use_skill(0x5A))
            inp.move_left()
            self.assertFalse(inp.is_pressed(0x25))
            self.assertFalse(inp.is_pressed(0x27))
            # raw chat tap bypasses the exclusive gate
            inp._tap_key(0x5A, 0.005)
            downs = [a["vk"] for a in inp.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [0x5A])
        finally:
            inp.end_chat_exclusive()
        inp.actions.clear()
        self.assertTrue(inp.key_press(0x5A))
        self.assertIn(0x5A, [a["vk"] for a in inp.actions if a["action"] == "key_down"])

    def test_chat_mode_detection_from_templates(self) -> None:
        import cv2
        import numpy as np
        svc = self.svc
        p0 = svc.vision.resolve("inven/1/dialog_chat_res3.spr")
        p1 = p0.with_name("1.png")
        if not p0.is_file() or not p1.is_file():
            self.skipTest("chat templates not installed")
        img0 = cv2.imread(str(p0), cv2.IMREAD_COLOR)
        img1 = cv2.imread(str(p1), cv2.IMREAD_COLOR)
        active = np.zeros((768, 1024, 3), dtype=np.uint8)
        active[743:743 + img0.shape[0], 0:img0.shape[1]] = img0
        inactive = np.zeros((768, 1024, 3), dtype=np.uint8)
        inactive[746:746 + img1.shape[0], 85:85 + img1.shape[1]] = img1
        with unittest.mock.patch.object(svc.input, "capture_game_window",
                                        return_value=active):
            self.assertIs(svc.chat._is_chat_mode_active(), True)
        with unittest.mock.patch.object(svc.input, "capture_game_window",
                                        return_value=inactive):
            self.assertIs(svc.chat._is_chat_mode_active(), False)
        with unittest.mock.patch.object(svc.input, "capture_game_window",
                                        return_value=None):
            self.assertIsNone(svc.chat._is_chat_mode_active())

    def test_send_chat_keeps_open_chat_and_types_without_extra_enter(self) -> None:
        from app.winapi.input import InputManager
        inp = InputManager(dry_run=False)
        keys: list[tuple[int, bool]] = []

        def fake_send(vk: int, up: bool) -> bool:
            keys.append((int(vk), bool(up)))
            return True

        modes = iter([True, False])  # chat open initially; closed after send
        inp._enable_chat_check = True
        inp._chat_mode_callback = lambda: next(modes, False)
        inp._send_key = fake_send  # type: ignore[method-assign]
        with unittest.mock.patch("app.winapi.input.time.sleep", return_value=None):
            ok = inp.send_chat("hi")
        self.assertTrue(ok)
        presses = [vk for vk, up in keys if not up]
        # no opening Enter when chat was already active; only final send Enter
        self.assertEqual(presses.count(0x0D), 1)
        self.assertIn(ord("H"), presses)
        self.assertIn(ord("I"), presses)
        self.assertFalse(inp.is_chat_exclusive())
        self.assertEqual([a["chars"] for a in inp.actions
                          if a["action"] == "send_chat"], [2])

    def test_send_chat_opens_inactive_chat_and_aborts_when_stuck(self) -> None:
        from app.winapi.input import InputManager
        inp = InputManager(dry_run=False)
        keys: list[tuple[int, bool]] = []
        inp._send_key = lambda vk, up: (keys.append((int(vk), bool(up))), True)[1]
        modes = iter([False, True, False])  # closed -> open after Enter -> closed after send
        inp._enable_chat_check = True
        inp._chat_mode_callback = lambda: next(modes, False)
        with unittest.mock.patch("app.winapi.input.time.sleep", return_value=None):
            self.assertTrue(inp.send_chat("hi"))
        presses = [vk for vk, up in keys if not up]
        self.assertEqual(presses.count(0x0D), 2)  # open + send

        # If chat can never be opened, abort without typing game hotkeys
        inp2 = InputManager(dry_run=False)
        keys2: list[tuple[int, bool]] = []
        inp2._send_key = lambda vk, up: (keys2.append((int(vk), bool(up))), True)[1]
        inp2._enable_chat_check = True
        inp2._chat_mode_callback = lambda: False
        with unittest.mock.patch("app.winapi.input.time.sleep", return_value=None):
            self.assertFalse(inp2.send_chat("hi"))
        presses2 = [vk for vk, up in keys2 if not up]
        self.assertNotIn(ord("H"), presses2)
        self.assertNotIn(ord("I"), presses2)
        self.assertTrue(any(a["action"] == "send_chat_abort" for a in inp2.actions))
        self.assertFalse(inp2.is_chat_exclusive())

    def test_combat_stops_while_chat_is_sending(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=100.0, y=100.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        svc.state.set_monsters([MonsterInfo(id=7, name="mob", hp=0, max_hp=0,
                                            x=150.0, y=100.0, alive=True,
                                            monster_type=11369, slot=7)])
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock(); svc.combat._clear_nav(); svc.combat._stop()
            svc.input.actions.clear()
            svc.coordinator.set_chat_sending(True)
            svc.combat._tick()
            p = svc.state.get().player
            self.assertEqual(p.state_name, "Idle")
            self.assertFalse(any(a["action"] == "key_down" for a in svc.input.actions))
            svc.coordinator.set_chat_sending(False)
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 7)
        finally:
            svc.coordinator.set_chat_sending(False)
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_loot_key_conflict_never_presses_other_actions(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {"auto_loot": True},
                                 "keys": {"key_jump": 17, "key_loot": 17}})
        svc.state.update_player(hp=100, max_hp=100, dead=False)
        svc.input.actions.clear()
        svc.bot_running = True
        try:
            # loot key = jump key (17/Ctrl): must not be pressed every 0.3s
            self.assertEqual(svc.input.loot_conflict(17), "Jump")
            svc.loot._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [])
            # a free key is sent normally
            svc.apply_config("bot", {"keys": {"key_loot": 84}})
            svc.loot._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys, [84])
            # colliding with a skill key (C = 67) is rejected too
            svc.apply_config("bot", {"keys": {"key_loot": 67}})
            svc.input.actions.clear()
            svc.loot._tick()
            self.assertEqual([a for a in svc.input.actions if a["action"] == "key_down"], [])
        finally:
            svc.bot_running = False

    def test_goc_party_packets_decode_and_apply(self) -> None:
        from app.net.goc_protocol import (
            MSG_PARTY_DISBAND, MSG_PARTY_HP_UPDATE, MSG_PARTY_INVITE_REQ,
            MSG_PARTY_LEAVE, MSG_PARTY_UPDATE, MSG_PLAYER_CHAT, MSG_RESPONSE_DIALOG,
            decode_goc_frame,
        )
        d = decode_goc_frame(build_party_invite_frame(77, "ThủLĩnh"))
        self.assertEqual((d["type"], d["session_id"], d["name"]),
                         (MSG_PARTY_INVITE_REQ, 77, "ThủLĩnh"))
        upd = decode_goc_frame(build_party_update_frame(100, [
            (0, 100, 45, "Leader"), (1, 200, 50, "Bob")]))
        self.assertEqual(upd["session_id"], 100)
        self.assertEqual(
            [(m["slot"], m["session_id"], m["level"], m["name"]) for m in upd["members"]],
            [(0, 100, 45, "Leader"), (1, 200, 50, "Bob")])
        hp = decode_goc_frame(build_party_hp_frame(200, 1000, 750, 500, 321))
        self.assertEqual((hp["type"], hp["session_id"], hp["max_hp"], hp["hp"],
                          hp["max_mp"], hp["mp"]),
                         (MSG_PARTY_HP_UPDATE, 200, 1000, 750, 500, 321))
        self.assertEqual(decode_goc_frame(build_party_leave_frame(200))["type"], MSG_PARTY_LEAVE)
        self.assertEqual(decode_goc_frame(build_party_disband_frame())["type"], MSG_PARTY_DISBAND)
        self.assertEqual(decode_goc_frame(build_response_dialog_frame(4321))["response_id"], 4321)
        self.assertEqual(decode_goc_frame(build_response_dialog_frame(4321))["type"],
                         MSG_RESPONSE_DIALOG)
        chat = decode_goc_frame(build_player_chat_frame("Alice", "pt", channel=1, session_id=9))
        self.assertEqual((chat["type"], chat["channel"], chat["session_id"],
                          chat["name"], chat["message"]),
                         (MSG_PLAYER_CHAT, 1, 9, "Alice", "pt"))

        svc = self.svc
        try:
            res = svc.ingest_goc_frame(build_party_update_frame(100, [
                (0, 100, 45, "Leader"), (1, 200, 50, "Bob")]))
            self.assertTrue(res["applied"])
            party = svc.state.get().party
            self.assertEqual([(m.session_id, m.name, m.level, m.slot, m.is_leader) for m in party],
                             [(100, "Leader", 45, 0, True), (200, "Bob", 50, 1, False)])
            self.assertTrue(svc.state.get().party_in_party)
            svc.ingest_goc_frame(build_party_hp_frame(200, 1000, 750, 500, 321))
            bob = [m for m in svc.state.get().party if m.session_id == 200][0]
            self.assertEqual((bob.hp, bob.max_hp, bob.mp, bob.max_mp), (750, 1000, 321, 500))
            svc.ingest_goc_frame(build_party_leave_frame(100))
            self.assertEqual(svc.state.get().party, [])
            svc.ingest_goc_frame(build_party_update_frame(0, [(0, 300, 10, "Solo")]))
            svc.ingest_goc_frame(build_party_disband_frame())
            self.assertEqual(svc.state.get().party, [])
            # PlayerChat packet -> state chat listener -> magic word invite queue
            svc.apply_config("party", {"party_auto_party": True,
                                       "party_by_magic_word": True,
                                       "party_magic_word": "pt"})
            svc.party.clear_pending()
            svc.bot_running = True
            res = svc.ingest_goc_frame(build_player_chat_frame("Alice", "pt"))
            self.assertTrue(res["applied"])
            self.assertEqual([n for n, _ts in svc.party._invite_queue], ["Alice"])
            svc.ingest_goc_frame(build_player_chat_frame("Alice", "not-pt"))
            self.assertEqual(len(svc.party._invite_queue), 1)
        finally:
            svc.bot_running = False
            svc.party.clear_pending()

    def test_party_auto_accept_packet_hook_like_original(self) -> None:
        from app.game.state import PartyMember
        svc = self.svc
        svc.apply_config("party", {
            "party_auto_accept": True, "party_accept_all": False,
            "use_blacklist": True, "party_blacklist": "BadGuy",
            "party_accept_only": "Alice\nBob",
        })
        svc.party.clear_pending()
        svc.bot_running = True
        try:
            attack_vk = svc.input._key_cfg("key_normal_attack", 32)
            # blacklist: rejected without pending accept or key spam
            svc.input.actions.clear()
            self.assertFalse(svc.party.handle_party_invite("BadGuy"))
            self.assertIsNone(svc.party._pending_accept)
            svc.ingest_goc_frame(build_party_invite_frame(55, "BadGuy"))
            self.assertIsNone(svc.party._pending_accept)
            self.assertEqual([a for a in svc.input.actions if a["action"] == "key_down"], [])
            # AcceptOnly: name not in list rejected, listed name accepted
            self.assertFalse(svc.party.handle_party_invite("Charlie"))
            self.assertIsNone(svc.party._pending_accept)
            res = svc.ingest_goc_frame(build_party_invite_frame(66, "Alice"))
            self.assertTrue(res["applied"])
            pend = svc.party._pending_accept
            self.assertIsNotNone(pend)
            self.assertEqual((pend["name"], pend["generation"]), ("Alice", 1))
            # wait thread presses key_normal_attack every 200 ms (not faster)
            t0 = pend["next_at"]
            svc.input.actions.clear()
            svc.party._tick_accept(t0)
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [attack_vk])
            self.assertAlmostEqual(pend["next_at"], t0 + 0.2, places=6)
            svc.input.actions.clear()
            svc.party._tick_accept(t0 + 0.05)
            self.assertEqual([a for a in svc.input.actions if a["action"] == "key_down"], [])
            svc.party._tick_accept(t0 + 0.2)
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs, [attack_vk])

            # newer invite replaces the older pending one (generation changes)
            svc.ingest_goc_frame(build_party_invite_frame(67, "Bob"))
            self.assertEqual(svc.party._pending_accept["name"], "Bob")
            self.assertEqual(svc.party._pending_accept["generation"], 2)

            # PartyUpdate containing the inviter -> joined: pending cleared
            svc.ingest_goc_frame(build_party_update_frame(67, [
                (0, 67, 40, "Bob"), (1, 1, 30, "Me")]))
            self.assertIsNone(svc.party._pending_accept)
        finally:
            svc.bot_running = False
            svc.party.clear_pending()
            svc.state.clear_party()

        # ResponseDialog clears a pending accept (server refused / dialog shown)
        svc.apply_config("party", {"party_blacklist": "", "party_accept_only": "",
                                   "party_auto_accept": True})
        svc.bot_running = True
        try:
            svc.ingest_goc_frame(build_party_invite_frame(88, "Alice"))
            self.assertIsNotNone(svc.party._pending_accept)
            res = svc.ingest_goc_frame(build_response_dialog_frame(999))
            self.assertTrue(res["applied"])
            self.assertIsNone(svc.party._pending_accept)

            # 10 s timeout
            svc.ingest_goc_frame(build_party_invite_frame(89, "Alice"))
            pend = svc.party._pending_accept
            svc.party._tick_accept(pend["deadline"] + 0.01)
            self.assertIsNone(svc.party._pending_accept)

            # bot stop clears pending on the next wait tick
            svc.ingest_goc_frame(build_party_invite_frame(90, "Alice"))
            svc.bot_running = False
            svc.party._tick_accept(time.monotonic())
            self.assertIsNone(svc.party._pending_accept)

            # chat sending: original does not spam keys / set pending
            svc.bot_running = True
            svc.coordinator.set_chat_sending(True)
            self.assertFalse(svc.party.handle_party_invite("Alice"))
            self.assertIsNone(svc.party._pending_accept)
            svc.coordinator.set_chat_sending(False)
            # auto accept disabled
            svc.apply_config("party", {"party_auto_accept": False})
            self.assertFalse(svc.party.handle_party_invite("Alice"))
        finally:
            svc.coordinator.set_chat_sending(False)
            svc.bot_running = False
            svc.party.clear_pending()
            svc.apply_config("party", {"party_auto_accept": True, "use_blacklist": False,
                                       "party_accept_only": ""})

    def test_party_check_frequency_halved(self) -> None:
        from app.features import party as party_mod
        self.assertEqual(party_mod.PARTY_TICK, 0.5)
        self.assertEqual(party_mod.DIALOG_CHECK_INTERVAL, 1.0)
        self.assertEqual(party_mod.PARTY_SCAN_INTERVAL, 10.0)
        self.assertEqual(party_mod.ACCEPT_KEY_INTERVAL, 0.2)
        self.assertEqual(party_mod.ACCEPT_TIMEOUT, 10.0)
        svc = self.svc
        svc.bot_running = True
        calls = {"dialog": 0, "scan": 0}
        try:
            with unittest.mock.patch.object(svc.party, "_check_auto_accept",
                                            side_effect=lambda: calls.__setitem__("dialog", calls["dialog"] + 1)), \
                    unittest.mock.patch.object(svc.party, "scan_party_members",
                                               side_effect=lambda: calls.__setitem__("scan", calls["scan"] + 1)), \
                    unittest.mock.patch.object(svc.party, "_update_shares"), \
                    unittest.mock.patch("app.features.party.time.monotonic", return_value=500.0):
                svc.party._next_dialog_check = 0.0
                svc.party._next_scan = 0.0
                svc.party._tick()
                self.assertEqual(calls, {"dialog": 1, "scan": 1})
                # same instant -> throttled (1.0 s dialog hook / 10 s scan hook)
                svc.party._tick()
                self.assertEqual(calls, {"dialog": 1, "scan": 1})
                # next dialog check only after 1.0 s, scan still throttled
                with unittest.mock.patch("app.features.party.time.monotonic", return_value=501.0):
                    svc.party._tick()
                self.assertEqual(calls, {"dialog": 2, "scan": 1})
                with unittest.mock.patch("app.features.party.time.monotonic", return_value=510.0):
                    svc.party._tick()
                self.assertEqual(calls, {"dialog": 3, "scan": 2})
        finally:
            svc.bot_running = False

    def test_party_scan_captures_screen_once(self) -> None:
        import numpy as np
        svc = self.svc
        img = np.zeros((32, 32, 3), dtype=np.uint8)
        calls = []
        svc.bot_running = True
        try:
            with unittest.mock.patch.object(svc.input, "capture_game_window",
                                            side_effect=lambda: (calls.append(1), img)[1]), \
                    unittest.mock.patch.object(svc.party, "find_template", return_value=None):
                self.assertEqual(svc.party.scan_party_members(), [])
        finally:
            svc.bot_running = False
        self.assertEqual(len(calls), 1)

    def test_combat_stays_inside_working_area(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "enable_jump": False, "auto_attack": True,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }})
        # Target below on another platform -> in_range false; combat approaches
        # horizontally but must stop at the working-area edge (portal side).
        m = MonsterInfo(id=11, name="NgạQuỷ", hp=0, max_hp=0, x=102.0, y=400.0,
                        alive=True, monster_type=11369, slot=11)
        svc.state.set_monsters([m])
        svc.state.update_player(x=150.0, y=100.0, hp=100, max_hp=100, direction=1)
        svc.bot_running = True
        try:
            svc.input.actions.clear()
            svc.combat._stop()
            svc.combat._move_dir = 0
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, keys)  # still inside area -> walks left
            svc.combat._stop()
            svc.state.update_player(x=100.0)
            svc.input.actions.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(0x25, keys)  # at min_x -> no longer walks left
            # right edge
            svc.combat._stop()
            svc.state.update_player(x=500.0)
            m2 = MonsterInfo(id=12, name="NgạQuỷ", hp=0, max_hp=0, x=120.0, y=400.0,
                             alive=True, monster_type=11369, slot=12)
            svc.state.set_monsters([m2])
            svc.input.actions.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(0x27, keys)
        finally:
            svc.bot_running = False
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_faces_target_before_attacking_even_while_moving(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False, "target_mode": 2,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
        }})
        svc.state.update_player(x=300.0, y=300.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=100, name="NgạQuỷ", hp=0, max_hp=0, x=150.0, y=300.0,
                        alive=True, monster_type=11369, slot=100)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.input.release_all_keys()
            svc.input.actions.clear()
            svc.combat._tick()
            actions = svc.input.actions
            downs = [(i, a["vk"]) for i, a in enumerate(actions) if a["action"] == "key_down"]
            self.assertIn(0x25, [vk for _, vk in downs])  # faces left
            skill_pos = next((i for i, vk in downs if vk in (67, 88, 90, 78)), None)
            face_pos = next((i for i, vk in downs if vk == 0x25), None)
            self.assertIsNotNone(skill_pos)
            self.assertLess(face_pos, skill_pos)  # face sent before skill
            self.assertEqual(svc.state.get().player.direction, -1)
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            # While patrol is holding Right, target behind (left) still gets
            # a facing tap before the skill without releasing Right.
            svc.ctx.extra["patrol_active"] = True
            svc.state.update_player(x=300.0, y=300.0, direction=1)
            svc.input.release_all_keys()
            svc.input.key_down(0x27)  # patrol moving right
            svc.combat._skill_ready_at.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            actions = svc.input.actions
            downs = [(i, a["vk"]) for i, a in enumerate(actions) if a["action"] == "key_down"]
            face_pos = next((i for i, vk in downs if vk == 0x25), None)
            skill_pos = next((i for i, vk in downs if vk in (67, 88, 90, 78)), None)
            self.assertIsNotNone(face_pos)
            self.assertIsNotNone(skill_pos)
            self.assertLess(face_pos, skill_pos)
            ups = [a["vk"] for a in actions if a["action"] == "key_up"]
            self.assertNotIn(0x27, ups)  # movement key not released by facing
        finally:
            svc.ctx.extra["patrol_active"] = False
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_faces_inward_when_against_left_or_right_wall(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False, "target_mode": 2,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
            "face_target": True, "facing_tolerance": 12,
        }})
        svc.state.set_monsters([])
        svc.bot_running = True
        try:
            # Against left boundary facing left -> must face right
            svc.state.update_player(x=104.0, y=200.0, direction=-1)
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.input.release_all_keys()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.direction, 1)
            keys = [a["vk"] for a in svc.input.actions
                    if a["action"] == "key_down"]
            self.assertIn(0x27, keys)  # facing tap right
            # Against right boundary facing right -> must face left
            svc.state.update_player(x=496.0, y=200.0, direction=1)
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.direction, -1)
            keys = [a["vk"] for a in svc.input.actions
                    if a["action"] == "key_down"]
            self.assertIn(0x25, keys)  # facing tap left
            # Away from walls: facing unchanged
            svc.state.update_player(x=300.0, y=200.0, direction=-1)
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.direction, -1)
            keys = [a["vk"] for a in svc.input.actions
                    if a["action"] == "key_down"]
            self.assertNotIn(0x27, keys)
            self.assertNotIn(0x25, keys)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_low_hovering_monster_is_flying_and_ignored(self) -> None:
        from app.game.controllers import select_target
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        # Hovering 34px above the low platform surface (live t49_s2 case):
        # old >60px heuristic missed it.
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=5, x=100, y=302, state=1, hp=11369, uid=0x5200005, kind=2), "server")
        # Ground monster at the exact surface height.
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=6, x=120, y=336, state=1, hp=11369, uid=0x5200006, kind=2), "server")
        mons = {m.id: m for m in svc.state.get().monsters}
        self.assertTrue(mons[5].is_fly)
        self.assertFalse(mons[6].is_fly)
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100)
        bot = dict(svc.config.bot.bot)
        bot.update({"ignore_fly_monster": True, "monster_filter": 0, "target_mode": 2,
                    "working_min_x": 0, "working_min_y": 0,
                    "working_max_x": 500, "working_max_y": 500,
                    "attack_range": 200, "higher_threshold": 31, "lower_threshold": 31})
        self.assertIsNone(select_target([mons[5]], svc.state.get().player, bot))
        self.assertEqual(select_target([mons[5], mons[6]], svc.state.get().player, bot).id, 6)
        bot["ignore_fly_monster"] = False
        self.assertEqual(select_target([mons[5]], svc.state.get().player, bot).id, 5)

    def test_returns_to_working_area_before_targeting_monsters(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False, "target_mode": 2,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
            "face_target": True,
        }})
        # player outside working area (left of min_x), monster inside area
        svc.state.update_player(x=40.0, y=200.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=110, name="NgạQuỷ", hp=0, max_hp=0, x=200.0, y=200.0,
                        alive=True, monster_type=11369, slot=110)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            self.assertEqual(svc.state.get().player.target_id, 0)
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)  # moves right toward the working area
            # Outside the working area: move + attack skills simultaneously,
            # while monster targeting stays restricted to the working area.
            self.assertTrue(any(k in (67, 88, 90, 78, 86, 66) for k in keys))
            # once at the working-area centre -> same-floor monster selected/attacked
            svc.state.update_player(x=300.0, y=250.0, hp=100, max_hp=100,
                                    mp=100, max_mp=100)
            svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat._skill_index = 0
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 110)
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertTrue(any(k in (67, 88, 90, 78, 86, 66) for k in keys))
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_start_position_saved_and_used_when_leaving_working_area(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_buff": False, "enable_jump": False, "lazy_mode": False,
            "working_min_x": 100, "working_min_y": 100,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=250.0, y=300.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        self.assertTrue(svc.start_bot())
        try:
            self.assertEqual(svc.combat._start_pos[1:], (250.0, 300.0))
            # Outside the right edge: return goal is the saved Start point
            # (250,300), not just the nearest area border (500,300).
            svc.state.update_player(x=560.0, y=300.0)
            st = svc.state.get()
            goal = svc.combat._return_goal(st.player, svc.config.bot.bot, None, st.map_key)
            self.assertEqual(goal, (250.0, 300.0))
            svc.combat._clear_nav(); svc.combat._stop(); svc.combat._reset_return_watch()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, keys)  # walks left toward saved Start x
            # Even in lazy mode, leaving the working area returns to Start.
            svc.apply_config("bot", {"bot": {"lazy_mode": True}})
            svc.combat._clear_nav(); svc.combat._stop(); svc.combat._reset_return_watch()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, keys)
        finally:
            svc.stop_bot()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._reset_return_watch()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_initial_outside_working_area_uses_standable_area_center(self) -> None:
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_buff": False, "enable_jump": True, "double_jump": True,
            "working_min_x": 64, "working_min_y": 300,
            "working_max_x": 256, "working_max_y": 420,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
        }, "skills": []})
        # Character starts outside the working area on the upper-left side.
        svc.state.set_monsters([])
        svc.state.update_player(x=50.0, y=20.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        self.assertTrue(svc.start_bot())
        try:
            # Working-area centre X = (64+256)/2 = 160; the low platform
            # surface at x=160 is y=336 (standable), so the saved start point
            # is (160,336) instead of the old nearest edge (64.5,336).
            self.assertAlmostEqual(svc.combat._start_pos[1], 160.0, places=3)
            self.assertAlmostEqual(svc.combat._start_pos[2], 336.0, places=3)
            nav = svc.navigator
            self.assertIsNotNone(nav)
            self.assertGreaterEqual(nav.platform_at(160.0, 336.0, y_tol=2.0), 0)
            st = svc.state.get()
            goal = svc.combat._return_goal(st.player, svc.config.bot.bot, nav, st.map_key)
            self.assertEqual(goal, (160.0, 336.0))
            svc.combat._clear_nav(); svc.combat._stop(); svc.combat._reset_return_watch()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)  # walks right toward the area centre
        finally:
            svc.stop_bot()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._reset_return_watch()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_return_from_off_surface_moves_instead_of_freezing(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "auto_buff": False, "enable_jump": True, "double_jump": True,
            "working_min_x": 32, "working_min_y": 300,
            "working_max_x": 192, "working_max_y": 350,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
        }, "skills": []})
        svc.state.set_monsters([])
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        self.assertTrue(svc.start_bot())
        try:
            # On the rope/off-surface at (112,80): nav has no platform there.
            svc.state.update_player(x=112.0, y=80.0)
            svc.combat._clear_nav(); svc.combat._stop(); svc.combat._reset_return_watch()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Returning To Area")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            # Walks left toward saved Start x=100 instead of only holding
            # Ctrl+Down (the old drop_down loop froze off-surface).
            self.assertIn(0x25, keys)
        finally:
            svc.stop_bot()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._reset_return_watch()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_return_watchdog_nudges_when_no_progress(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": True, "double_jump": True,
            "working_min_x": 100, "working_min_y": 200,
            "working_max_x": 200, "working_max_y": 300,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=150.0, y=150.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        svc.combat.set_start_position("", 150.0, 250.0)
        svc.bot_running = True
        try:
            st = svc.state.get()
            p = st.player
            bot = svc.config.bot.bot
            svc.combat._clear_nav(); svc.combat._stop(); svc.combat._reset_return_watch()
            svc.input.actions.clear()
            # Same x as Start, only vertically outside: no progress occurs.
            svc.combat._return_to_working_area(p, bot, None, st, 100.0)
            svc.input.actions.clear()
            # >1.2s with no movement -> watchdog nudges sideways.
            svc.combat._return_to_working_area(p, bot, None, st, 101.5)
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertTrue(any(k in (0x25, 0x27) for k in keys), keys)
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._reset_return_watch()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_same_floor_target_preferred_over_other_floor(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("floor_test", build_jump_map(9), select=True)
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": True, "double_jump": True,
            "target_mode": 2, "ignore_fly_monster": False,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 200, "min_range": 10, "monster_filter": 0,
        }})
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        # A is on the upper floor (closer in 2D), B is on player's floor
        a = MonsterInfo(id=201, name="Quái trên", hp=0, max_hp=0, x=112.0, y=304.0,
                        alive=True, monster_type=11369, slot=201)
        b = MonsterInfo(id=202, name="Quái cùng tầng", hp=0, max_hp=0, x=150.0, y=336.0,
                        alive=True, monster_type=11369, slot=202)
        svc.state.set_monsters([a, b])
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat._tick()
            # same-floor B must be chosen even though A is 2D-closer
            self.assertEqual(svc.state.get().player.target_id, 202)
            # B disappears -> fall back to the other-floor target A
            svc.state.set_monsters([a])
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 201)
            # B appears again on player's floor -> switch priority to B
            svc.state.set_monsters([a, b])
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.update_player(x=100.0, y=336.0)
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 202)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_monster_in_front_on_same_floor_attacked_not_run_past(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        # continuous slope across cell rows (see NavigatorTests): player and
        # monster ahead are on the same physical floor.
        width, height = 8, 4
        def layer(spec):
            out = bytearray()
            for col in range(width):
                for row in range(height):
                    item = spec.get((col, row))
                    out += make_cell(*item) if item is not None else make_cell()
            return bytes(out)
        # continuous slope crossing rows 2 -> 3: col0..1 row2 y=92,
        # col2..7 row3 y=100 (step 8px at cell boundary, still same floor)
        spec = {(0, 2): (1, 1, [28] * 32), (1, 2): (1, 1, [28] * 32)}
        for c in range(2, 8):
            spec[(c, 3)] = (1, 1, [4] * 32)
        raw = struct.pack("<II", width, height) + layer(spec) + layer({})
        svc.ingest_map_binary("slope_test", raw, select=True)
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": True, "target_mode": 2,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }})
        # player left on row2 slope y=92, monster ahead right on row3 y=100
        svc.state.update_player(x=10.0, y=92.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=90, name="NgạQuỷ", hp=0, max_hp=0, x=230.0, y=100.0,
                        alive=True, monster_type=11369, slot=90)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.input.actions.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            # same-floor target ahead far -> approaches/moves toward it while
            # keeping it as target (never classifies as another floor)
            self.assertEqual(svc.state.get().player.target_id, 90)
            self.assertIn(0x27, keys)
            # close the distance: in range -> skill cast instead of running past
            svc.state.update_player(x=125.0, y=100.0)
            svc.combat._stop()
            svc.input.actions.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(svc.state.get().player.target_id, 90)
            self.assertTrue(any(k in (67, 88, 90, 78) for k in keys))
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_patrol_moves_and_uses_skills_at_the_same_time(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False, "target_mode": 2,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }})
        svc.state.update_player(x=100.0, y=300.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=80, name="NgạQuỷ", hp=0, max_hp=0, x=250.0, y=300.0,
                        alive=True, monster_type=11369, slot=80)
        svc.state.set_monsters([m])
        svc.ctx.extra["patrol_active"] = True
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock()
            svc.combat._skill_ready_at.clear()
            svc.combat._last_attack = 0.0
            svc.combat._stop()
            svc.input.actions.clear()
            svc.input.key_down(0x27)  # patrol holding Right
            svc.input.actions.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            # skill cast happened while moving (no stop_move / no key_up Right)
            self.assertTrue(any(k in (67, 88, 90, 78) for k in keys))
            ups = [a["vk"] for a in svc.input.actions if a["action"] == "key_up"]
            self.assertNotIn(0x27, ups)
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            self.assertEqual(svc.state.get().player.target_id, 80)
        finally:
            svc.ctx.extra["patrol_active"] = False
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_working_area_only_targets_selected_name_and_holds(self) -> None:
        from app.game.controllers import (
            must_hold_for_working_area, select_target,
        )
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False,
            "working_min_x": 100, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100,
            "monster_filter": 11369, "target_mode": 2,
        }})
        svc.state.update_player(x=300.0, y=300.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        other = MonsterInfo(id=31, name="QuỷLửaVương", hp=0, max_hp=0, x=380.0, y=300.0,
                            alive=True, monster_type=11619, slot=31)
        outside = MonsterInfo(id=32, name="NgạQuỷ", hp=0, max_hp=0, x=900.0, y=300.0,
                              alive=True, monster_type=11369, slot=32)
        bot = svc.config.bot.bot
        monsters = [other, outside]
        # Strict monster-name filter: selected type absent from working area
        # -> no target, stand still (never attack other monster names).
        self.assertIsNone(select_target(monsters, svc.state.get().player, bot))
        self.assertTrue(must_hold_for_working_area(monsters, bot))
        svc.state.set_monsters(monsters)
        svc.bot_running = True
        try:
            svc.input.actions.clear()
            svc.combat._stop()
            svc.combat._move_dir = 0
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertFalse(any(v in (0x25, 0x27) for v in downs))
            self.assertEqual(svc.state.get().player.state_name, "Idle")
            self.assertEqual(svc.state.get().player.target_id, 0)
            # selected name inside the working area -> selected and attacked
            inside = MonsterInfo(id=33, name="NgạQuỷ", hp=0, max_hp=0, x=450.0, y=300.0,
                                 alive=True, monster_type=11369, slot=33)
            all_m = [other, outside, inside]
            self.assertEqual(select_target(all_m, svc.state.get().player, bot).id, 33)
            self.assertFalse(must_hold_for_working_area(all_m, bot))
            svc.state.set_monsters(all_m)
            svc.input.actions.clear()
            svc.combat._clear_target_lock()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 33)
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            # selected monster only outside working area -> stop, idle
            outside2 = MonsterInfo(id=34, name="NgạQuỷ", hp=0, max_hp=0, x=600.0, y=300.0,
                                   alive=True, monster_type=11369, slot=34)
            svc.state.set_monsters([other, outside2])
            svc.input.actions.clear()
            svc.combat._clear_target_lock()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Idle")
            self.assertEqual(svc.state.get().player.target_id, 0)
            # patrol must also stand still when the selected monster name is
            # absent from the working area (no waypoint movement)
            svc.config.update_patrol("flat_test", "default", {
                "working_min_x": -300, "working_max_x": 300,
                "waypoints": [{"x": 450.0, "y": 300.0, "dwell": 0}],
            })
            svc.apply_config("bot", {"patrol": {
                "patrol_use_waypoints": True, "patrol_sweep_mode": True,
            }})
            svc.state.set_map("flat_test")
            svc.state.update_player(x=300.0, y=300.0, hp=100, max_hp=100)
            svc.state.set_monsters([other, outside2])
            svc.input.actions.clear()
            svc.patrol._active = True
            svc.patrol._tick()
            self.assertFalse(bool(svc.ctx.extra.get("patrol_active")))
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(0x27, downs)
            # a matching monster inside the area lets patrol move again
            inside2 = MonsterInfo(id=35, name="NgạQuỷ", hp=0, max_hp=0, x=360.0, y=300.0,
                                  alive=True, monster_type=11369, slot=35)
            svc.state.set_monsters([other, outside2, inside2])
            svc.input.actions.clear()
            svc.patrol._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)
            self.assertTrue(bool(svc.ctx.extra.get("patrol_active")))
        finally:
            svc.bot_running = False
            svc.combat._stop()
            svc.patrol._deactivate()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_jump_escalates_and_reach_timeout_skips_target(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("jump_test", build_jump_map(6), select=True)
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        # physics navigator's jump edge takes off at the platform cell center
        # x=112 and is a vertical jump (takeoff == landing x)
        svc.state.update_player(x=112.0, y=336.0, hp=100, max_hp=100, direction=1)
        m = MonsterInfo(id=70, name="Quái trên", hp=0, max_hp=0, x=170.0, y=208.0,
                        alive=True, monster_type=11369, slot=70)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.combat._stop()
            svc.combat._move_dir = 0
            svc.combat._clear_nav()
            svc.combat._reset_reach_timer()
            svc.combat._reset_jumpup()
            svc.combat._unreachable_targets.clear()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual([s.action for s in svc.combat._nav_plan[:1]], ["jump"])
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            # target above: prioritize double jump (Up twice), never single Up
            self.assertEqual(downs.count(0x26), 2)
            self.assertNotIn(17, downs)
            self.assertEqual(svc.combat._manual_queue, [])

            def miss_once() -> None:
                # leave the ground, then fall back onto the source platform
                svc.state.update_player(x=112.0, y=320.0)
                svc.combat._tick()
                svc.state.update_player(x=112.0, y=336.0)
                svc.combat._nav_step_started -= 0.5
                svc.combat._tick()

            miss_once()
            self.assertEqual(svc.combat._nav_retries, 1)
            svc.input.actions.clear()
            svc.combat._tick()  # retry #1: Ctrl+Up high jump
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(17, downs)
            self.assertIn(0x26, downs)
            miss_once()
            self.assertEqual(svc.combat._nav_retries, 2)
            svc.input.actions.clear()
            svc.combat._tick()  # retry #2: high jump again
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(17, downs)
            self.assertIn(0x26, downs)
            # 10s reach threshold: still not reached -> skip target, stand still
            svc.combat._reach_target_since -= 10.5
            svc.input.actions.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.state_name, "Idle")
            self.assertEqual(st.target_id, 0)
            self.assertIn(("jump_test", 70), svc.combat._unreachable_targets)
            # next tick: target still excluded -> no movement/jump input
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertFalse(any(v in (0x25, 0x26, 0x27, 17) for v in downs))
            self.assertEqual(svc.state.get().player.state_name, "Idle")
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._unreachable_targets.clear()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_fallback_jump_up_escalates_and_times_out(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "higher_threshold": 31, "lower_threshold": 31,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        m = MonsterInfo(id=71, name="Quái trên", hp=0, max_hp=0, x=105.0, y=296.0,
                        alive=True, monster_type=11369, slot=71)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.combat._clear_nav()
            svc.combat._reset_jumpup()
            svc.combat._reset_reach_timer()
            svc.combat._unreachable_targets.clear()
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            # target above: attempt 0 = double jump (Up twice)
            self.assertEqual(downs.count(0x26), 2)
            self.assertNotIn(17, downs)
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._tick()  # attempt 1: Ctrl+Up high jump
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs.count(0x26), 1)
            self.assertEqual(downs.count(17), 1)
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._tick()  # attempt 2: Ctrl+Up high jump again
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(17, downs)
            self.assertIn(0x26, downs)
            # jump-up retry deadline (10s) skips the unreachable target
            svc.combat._jumpup_since -= 10.5
            svc.combat._last_jump = 0.0
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.state_name, "Idle")
            self.assertEqual(svc.state.get().player.target_id, 0)
            self.assertIn(("", 71), svc.combat._unreachable_targets)
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._unreachable_targets.clear()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_combat_jumps_up_when_monster_above(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "higher_threshold": 31, "lower_threshold": 31,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 5000, "working_max_y": 5000,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=100.0, y=300.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        svc.bot_running = True
        try:
            # far below horizontally: walks right without jumping
            m_far = MonsterInfo(id=20, name="NgạQuỷ", hp=0, max_hp=0, x=900.0, y=150.0,
                                alive=True, monster_type=11369, slot=20)
            svc.state.set_monsters([m_far])
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._stop()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)
            self.assertNotIn(0x26, keys)
            self.assertNotIn(17, keys)
            # high ledge (gap 180): hold Ctrl (17) + press Up (0x26)
            m_up = MonsterInfo(id=21, name="NgạQuỷ", hp=0, max_hp=0, x=150.0, y=120.0,
                               alive=True, monster_type=11369, slot=21)
            svc.state.set_monsters([m_up])
            svc.state.update_player(x=100.0, y=300.0)
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs.count(0x26), 1)
            self.assertEqual(downs.count(17), 1)  # Ctrl held as modifier
            self.assertLess(downs.index(17), downs.index(0x26))
            self.assertEqual(svc.state.get().player.state_name, "Jumping Up")
            # throttled: immediate second tick must not press jump again
            svc.input.actions.clear()
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(0x26, downs)
            # slightly higher (gap 100): press Up twice (double jump), no Ctrl
            m_up2 = MonsterInfo(id=22, name="NgạQuỷ", hp=0, max_hp=0, x=150.0, y=200.0,
                                alive=True, monster_type=11369, slot=22)
            svc.state.set_monsters([m_up2])
            svc.state.update_player(x=100.0, y=300.0)
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs.count(0x26), 2)
            self.assertNotIn(17, downs)
            # small step (gap 40): target above -> prefer double jump (Up twice)
            m_up3 = MonsterInfo(id=23, name="NgạQuỷ", hp=0, max_hp=0, x=100.0, y=260.0,
                                alive=True, monster_type=11369, slot=23)
            svc.state.set_monsters([m_up3])
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(downs.count(0x26), 2)
            self.assertNotIn(17, downs)
        finally:
            svc.bot_running = False
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_nearest_target_locked_until_dead_then_next_nearest(self) -> None:
        from app.game.controllers import select_target
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False, "target_mode": 2,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 1000, "working_max_y": 1000,
            "attack_range": 500, "min_range": 10, "monster_filter": 0,
            "priority_boss": False, "ignore_fly_monster": False,
        }})
        svc.state.update_player(x=100.0, y=300.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        a = MonsterInfo(id=1, name="A", hp=0, max_hp=0, x=150.0, y=300.0,
                        alive=True, monster_type=11369, slot=1)
        b = MonsterInfo(id=2, name="B", hp=0, max_hp=0, x=220.0, y=300.0,
                        alive=True, monster_type=11369, slot=2)
        c = MonsterInfo(id=3, name="C", hp=0, max_hp=0, x=400.0, y=300.0,
                        alive=True, monster_type=11369, slot=3)
        svc.state.set_monsters([c, b, a])  # shuffled order still picks nearest
        svc.bot_running = True
        try:
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 1)
            # Another monster becomes closer, but the locked target is kept
            # until it dies (no random back-and-forth switching).
            b_near = MonsterInfo(id=2, name="B", hp=0, max_hp=0, x=130.0, y=300.0,
                                 alive=True, monster_type=11369, slot=2)
            a_far = MonsterInfo(id=1, name="A", hp=0, max_hp=0, x=450.0, y=300.0,
                                alive=True, monster_type=11369, slot=1)
            svc.state.set_monsters([b_near, a_far, c])
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 1)
            # #1 dies -> next nearest is #2
            svc.state.set_monsters([b_near, c])
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 2)
            # #2 dies -> next nearest is #3
            svc.state.set_monsters([c])
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 3)
            # deterministic tie-break: equal distance picks lowest id
            t1 = MonsterInfo(id=10, name="T1", hp=0, max_hp=0, x=100.0, y=360.0,
                             alive=True, monster_type=11369)
            t2 = MonsterInfo(id=5, name="T2", hp=0, max_hp=0, x=100.0, y=240.0,
                             alive=True, monster_type=11369)
            bot = dict(svc.config.bot.bot)
            self.assertEqual(select_target([t1, t2], svc.state.get().player, bot).id, 5)
            # true 2D distance: 60u right beats 80u above (old metric picked up)
            up = MonsterInfo(id=20, name="Up", hp=0, max_hp=0, x=100.0, y=220.0,
                             alive=True, monster_type=11369)
            right = MonsterInfo(id=21, name="Right", hp=0, max_hp=0, x=160.0, y=300.0,
                                alive=True, monster_type=11369)
            self.assertEqual(select_target([up, right], svc.state.get().player, bot).id, 21)
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_manual_queue_prefers_ctrl_down_when_target_below(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "higher_threshold": 31, "lower_threshold": 31,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        # target below, outside raw vertical attack range (dy=84 > 31+40)
        m = MonsterInfo(id=72, name="Quái dưới", hp=0, max_hp=0, x=200.0, y=420.0,
                        alive=True, monster_type=11369, slot=72)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.combat._clear_nav()
            svc.combat._reset_reach_timer()
            svc.combat._reset_jumpup()
            svc.combat._unreachable_targets.clear()
            svc.input.actions.clear()
            svc.combat._last_jump = 0.0
            svc.combat._move_dir = 0
            svc.combat._tick()
            downs = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, downs)  # move right toward target x
            self.assertIn(17, downs)    # Ctrl modifier
            self.assertIn(0x28, downs)  # Ctrl+Down drop
            self.assertLess(downs.index(0x27), downs.index(17))
            self.assertLess(downs.index(17), downs.index(0x28))
            self.assertEqual(svc.state.get().player.state_name, "Approaching")
            self.assertEqual(svc.combat._manual_queue, [])
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.combat._unreachable_targets.clear()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_lock_map_warp_detection_and_return(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.apply_config("bot", {"bot": {
            "return_to_previous_map": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 5000, "working_max_y": 5000,
        }})
        svc.bot_running = True
        svc.lockmap.on_bot_start("map_a")
        try:
            self.assertEqual(svc.lockmap.lock_map, "map_a")
            self.assertTrue(svc.snapshot()["lock_map"]["enabled"])
            svc.state.set_map("map_a")
            # first UDP position only initialises the previous sample
            svc._handle_live_udp(build_live_udp_pos(100.0, 200.0, moving=False, face=1))
            self.assertFalse(svc.lockmap.returning)
            # small movement does not count as a warp
            svc._handle_live_udp(build_live_udp_pos(300.0, 200.0, moving=True, face=1))
            self.assertEqual(svc.state.get().map_key, "map_a")
            # stale monsters from map_a
            svc.state.set_monsters([MonsterInfo(id=1, name="NgạQuỷ", hp=0, max_hp=0,
                                                x=500.0, y=200.0, alive=True,
                                                monster_type=11369, slot=1)])
            # teleport to another map: huge UDP jump -> deferred confirmation
            rec = svc._handle_live_udp(build_live_udp_pos(4000.0, 1050.0, moving=False, face=1))
            self.assertIsNotNone(rec)
            self.assertTrue(svc.ctx.extra.get("warp_pending"))
            self.assertEqual(svc.state.get().map_key, "map_a")  # kept until confirmed
            snap = svc.lockmap.snapshot()
            self.assertFalse(snap["returning"])
            # combat pauses while the warp is being confirmed
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual([a for a in svc.input.actions if a["action"] == "key_down"], [])
            self.assertEqual(svc.state.get().player.state_name, "Waiting For Map")
            # no entity updates arrive (town map) -> confirmed by timeout
            svc._warp_candidate["since"] = time.monotonic() - 10.0
            svc.check_warp_timeout()
            self.assertFalse(svc.ctx.extra.get("warp_pending"))
            self.assertEqual(svc.state.get().map_key, "")   # map identity reset
            self.assertEqual(svc.state.get().monsters, [])  # stale monsters cleared
            snap = svc.lockmap.snapshot()
            self.assertTrue(snap["returning"])
            self.assertTrue(snap["pending"])
            self.assertTrue(svc.lockmap.is_blocking())
            # combat must stay idle while the lock-map controller returns
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual([a for a in svc.input.actions if a["action"] == "key_down"], [])
            # once grace expires it walks toward the entry portal and tries keys
            svc.lockmap._pending_since = time.monotonic() - 10.0
            svc.state.update_player(x=3800.0, y=1050.0)
            svc.input.actions.clear()
            svc.lockmap._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)  # walks right toward entry portal at x=4000
            svc.lockmap._stop_move()
            svc.state.update_player(x=4000.0, y=1050.0)
            svc.input.actions.clear()
            svc.lockmap._last_key = 0.0
            svc.lockmap._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertTrue(any(k in (0x26, 0x28) for k in keys))  # portal key
            # map identified as another hunting map -> return target stays entry portal
            svc.state.set_map("map_b")
            self.assertTrue(svc.lockmap.returning)
            self.assertEqual(tuple(svc.lockmap.snapshot()["portal"]), (4000.0, 1050.0))
            # map identification back on the lock map ends the return
            svc.state.set_map("map_a")
            self.assertFalse(svc.lockmap.returning)
            self.assertFalse(svc.lockmap.is_blocking())
            self.assertEqual(svc.state.get().map_key, "map_a")
            # second round: warp into a town-like map without entity updates
            # (map_key cleared after warp); landing back near the portal we left
            # from is detected by position and ends the return as well.
            svc.lockmap.on_bot_start("map_a")
            svc.state.set_map("map_a")
            svc._handle_live_udp(build_live_udp_pos(100.0, 200.0, moving=False, face=1))
            svc._handle_live_udp(build_live_udp_pos(4000.0, 1050.0, moving=False, face=1))
            self.assertTrue(svc.ctx.extra.get("warp_pending"))
            svc._warp_candidate["since"] = time.monotonic() - 10.0
            svc.check_warp_timeout()
            self.assertEqual(svc.state.get().map_key, "")
            self.assertTrue(svc.lockmap.returning)
            svc.state.set_map("map_b")
            svc._handle_live_udp(build_live_udp_pos(3990.0, 1050.0, moving=False, face=1))
            svc._handle_live_udp(build_live_udp_pos(110.0, 205.0, moving=False, face=1))
            self.assertTrue(svc.ctx.extra.get("warp_pending"))
            # returning to the lock map is confirmed by entity map identification
            svc._confirm_warp("map_a", time.monotonic())
            self.assertFalse(svc.lockmap.returning)
            self.assertFalse(svc.lockmap.is_blocking())
            self.assertEqual(svc.lockmap.lock_map, "map_a")
            self.assertEqual(svc.state.get().map_key, "map_a")
        finally:
            svc.bot_running = False
            svc.lockmap.on_bot_stop()
            svc.input.release_all_keys()

    def test_lock_map_ignores_normal_jump_vertical_delta(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {"return_to_previous_map": True}})
        svc.bot_running = True
        svc.lockmap.on_bot_start("map_a")
        try:
            svc.state.set_map("map_a")
            svc._handle_live_udp(build_live_udp_pos(300.0, 300.0, moving=False, face=1))
            # normal jump/double jump vertical change (~380u) is NOT a map warp
            svc._handle_live_udp(build_live_udp_pos(300.0, 680.0, moving=True, face=1))
            self.assertEqual(svc.state.get().map_key, "map_a")
            self.assertFalse(svc.lockmap.returning)
            self.assertFalse(svc.lockmap.is_blocking())
            # a real portal warp (thousands of units away) is a candidate,
            # confirmed after no entity updates arrive (town map)
            svc._handle_live_udp(build_live_udp_pos(4000.0, 1050.0, moving=False, face=1))
            self.assertTrue(svc.ctx.extra.get("warp_pending"))
            self.assertEqual(svc.state.get().map_key, "map_a")
            svc._warp_candidate["since"] = time.monotonic() - 10.0
            svc.check_warp_timeout()
            self.assertEqual(svc.state.get().map_key, "")
            self.assertTrue(svc.lockmap.returning)
        finally:
            svc.bot_running = False
            svc.lockmap.on_bot_stop()
            svc.input.release_all_keys()

    def test_live_detect_worker_uses_strict_identify(self) -> None:
        svc = self.svc
        tmp = Path(tempfile.mkdtemp(prefix="goc_live_ident_"))
        try:
            pa = tmp / "map_a.map"
            pb = tmp / "map_b.map"
            pa.write_bytes(build_ident_map_a())
            pb.write_bytes(build_ident_map_b())
            pts = build_ident_points()
            files = [("map_a", pa), ("map_b", pb)]
            svc.state.set_map("")
            svc._live_slots.clear()
            with unittest.mock.patch.object(svc.maps, "_map_files", return_value=files):
                svc._live_detect_worker(pts, svc._live_map_epoch)
            # strict matcher picks the real map (legacy identify_map -> map_b)
            self.assertEqual(svc.state.get().map_key, "map_a")
        finally:
            svc.state.set_map("")
            shutil.rmtree(tmp, ignore_errors=True)

    def test_intra_map_teleport_does_not_reload_map(self) -> None:
        """A big position jump inside the same map (dash/teleport skill) must
        not clear map_key or reload the map."""
        svc = self.svc
        svc.apply_config("bot", {"bot": {"return_to_previous_map": True}})
        svc.bot_running = True
        svc.lockmap.on_bot_start("flat_test")
        try:
            svc.state.set_map("flat_test")
            svc._handle_live_udp(build_live_udp_pos(100.0, 100.0, moving=False, face=1))
            with unittest.mock.patch.object(svc, "_load_map", wraps=svc._load_map) as lm:
                # teleport far inside the same map (flat_test is 2560x640)
                svc._handle_live_udp(build_live_udp_pos(1600.0, 500.0, moving=False, face=1))
                self.assertTrue(svc.ctx.extra.get("warp_pending"))
                self.assertEqual(svc.state.get().map_key, "flat_test")
                # fresh entity updates of the SAME map arrive -> identify flat_test
                for s, (px, py) in enumerate(IRREGULAR_POINTS[:8]):
                    svc.ingest_raw_packets(build_live_entity_frame(
                        slot=s, x=int(px), y=int(py), state=1, hp=11369,
                        uid=0x5200000 + s, kind=2), "server")
                deadline = time.time() + 4.0
                while time.time() < deadline and svc.ctx.extra.get("warp_pending"):
                    time.sleep(0.05)
            self.assertFalse(svc.ctx.extra.get("warp_pending"))
            self.assertEqual(svc.state.get().map_key, "flat_test")
            self.assertFalse(svc.lockmap.returning)
            self.assertFalse(svc.lockmap.is_blocking())
            self.assertGreaterEqual(len(svc.state.get().monsters), 8)
            self.assertEqual(lm.call_count, 0)  # no map reload for same-map teleport
        finally:
            svc.bot_running = False
            svc.lockmap.on_bot_stop()
            svc.input.release_all_keys()

    def test_lock_map_first_identified_map_becomes_lock(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {"return_to_previous_map": True}})
        svc.bot_running = True
        svc.lockmap.on_bot_start("")
        try:
            self.assertEqual(svc.lockmap.lock_map, "")
            svc.state.set_map("map_first")
            self.assertEqual(svc.lockmap.lock_map, "map_first")
            svc.state.set_map("map_other")
            self.assertTrue(svc.lockmap.returning)
            svc.state.set_map("map_first")
            self.assertFalse(svc.lockmap.returning)
        finally:
            svc.bot_running = False
            svc.lockmap.on_bot_stop()

    def test_live_flying_monster_detection_and_ignore_fly(self) -> None:
        from app.game.controllers import select_target
        from app.game.state import MonsterInfo
        svc = self.svc
        # live entity before the map graph exists: initially not classified
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=0, x=100, y=216, state=1, hp=11369, uid=0x5100000, kind=2), "server")
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        # refresh after map load: 120 units above the low platform -> flying
        monsters = {m.id: m for m in svc.state.get().monsters}
        self.assertTrue(monsters[0].is_fly)
        # ground monster on the low platform surface -> not flying
        svc.ingest_raw_packets(build_live_entity_frame(
            slot=1, x=120, y=336, state=1, hp=11369, uid=0x5100001, kind=2), "server")
        monsters = {m.id: m for m in svc.state.get().monsters}
        self.assertFalse(monsters[1].is_fly)
        # ignore_fly_monster skips the flying one
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100)
        bot = dict(svc.config.bot.bot)
        bot.update({"ignore_fly_monster": True, "monster_filter": 0, "target_mode": 2,
                    "working_min_x": 0, "working_min_y": 0,
                    "working_max_x": 500, "working_max_y": 500,
                    "attack_range": 200, "higher_threshold": 31, "lower_threshold": 31})
        self.assertIsNone(select_target([monsters[0]], svc.state.get().player, bot))
        bot["ignore_fly_monster"] = False
        self.assertEqual(select_target([monsters[0]], svc.state.get().player, bot).id, 0)

    def test_ground_monster_no_jump_attack(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True,
            "allow_attack_while_jumping": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }})
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100,
                                mp=100, max_mp=100, direction=1)
        # Ground monster slightly higher in y (same platform): no jump attack.
        m = MonsterInfo(id=40, name="Quái đất", hp=0, max_hp=0, x=120.0, y=306.0,
                        alive=True, is_fly=False, monster_type=11369, slot=40)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.input.actions.clear()
            svc.combat._last_attack = 0.0
            svc.combat._skill_ready_at.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.state_name, "Attacking")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertNotIn(0x26, keys)  # no jump
            self.assertNotIn(17, keys)    # no high-jump modifier
            # Flying monster at the same spot: jump attack is used.
            m_fly = MonsterInfo(id=41, name="Quái bay", hp=0, max_hp=0, x=120.0, y=306.0,
                                alive=True, is_fly=True, monster_type=11369, slot=41)
            svc.state.set_monsters([m_fly])
            svc.input.actions.clear()
            svc.combat._last_attack = 0.0
            svc.combat._skill_ready_at.clear()
            svc.combat._tick()
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertEqual(keys.count(0x26), 2)  # double jump (Up twice)
        finally:
            svc.bot_running = False
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_combat_uses_platform_route(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_jump_map(6), select=True)
        self.assertIsNotNone(svc.navigator)
        self.assertEqual(svc.state.get().map_key, "nav_test")
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        m = MonsterInfo(id=30, name="Quái tầng trên", hp=0, max_hp=0,
                        x=170.0, y=208.0, alive=True, monster_type=11369, slot=30)
        svc.state.set_monsters([m])
        svc.state.update_player(x=40.0, y=336.0, hp=100, max_hp=100, direction=1)
        svc.bot_running = True
        try:
            # original graph route: JumpN_R edge from col 1 -> col 6 (row 6)
            svc.input.actions.clear()
            svc.combat._stop()
            svc.combat._move_dir = 0
            svc.combat._tick()
            self.assertEqual([s.action for s in svc.combat._nav_plan[:1]], ["jump"])
            self.assertEqual(svc.combat._nav_plan[0].raw_action, "JumpN_R")
            self.assertEqual(svc.state.get().player.state_name, "Jumping Up")
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)     # moves right toward the landing X
            self.assertEqual(keys.count(0x26), 2)  # double jump (Up twice)
            # mid-air tick, then land on the destination platform
            svc.combat._stop()
            svc.state.update_player(x=150.0, y=170.0)
            svc.combat._tick()
            svc.input.actions.clear()
            svc.state.update_player(x=208.0, y=208.0)
            svc.combat._tick()
            self.assertEqual(svc.combat._nav_plan, [])
            self.assertEqual(svc.state.get().player.state_name, "Attacking")
            self.assertEqual(svc.state.get().player.target_id, 30)
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_target_on_lower_floor_drops_down_before_attacking(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("stacked_test", build_stacked_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        svc.state.update_player(x=76.0, y=208.0, hp=100, max_hp=100, direction=1)
        m = MonsterInfo(id=60, name="Quái tầng dưới", hp=0, max_hp=0,
                        x=150.0, y=272.0, alive=True, monster_type=11369, slot=60)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            # dx=74, dy=64 are inside the raw attack range, but target is on a
            # lower floor -> must drop down with Ctrl+Down first.
            svc.input.actions.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.state_name, "Falling")
            self.assertEqual([s.action for s in svc.combat._nav_plan[:1]], ["drop_down"])
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x28, keys)  # Down
            self.assertIn(17, keys)    # Ctrl (key_jump modifier)
            # after dropping to the lower floor it attacks
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.update_player(x=76.0, y=272.0)
            svc.input.actions.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.state_name, "Attacking")
            self.assertEqual(st.target_id, 60)
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_floor_detection_moves_to_same_floor_before_attacking(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        # Player on low platform (row 10, y=336); target on the lower platform
        # (row 12, y=400) at dx=80, dy=64 -> raw range check would allow
        # attacking from above, but floors differ so the bot must move down.
        svc.state.update_player(x=150.0, y=336.0, hp=100, max_hp=100, direction=1)
        m = MonsterInfo(id=50, name="Quái tầng dưới", hp=0, max_hp=0,
                        x=230.0, y=400.0, alive=True, monster_type=11369, slot=50)
        svc.state.set_monsters([m])
        svc.bot_running = True
        try:
            svc.input.actions.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.state_name, "Falling")  # walks off edge, no attack yet
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x27, keys)  # moves right toward the lower platform
            snap = svc.snapshot()["navigation"]
            self.assertTrue(snap["available"])
            self.assertFalse(snap["same_floor"])
            self.assertNotEqual(snap["player_floor_id"], snap["target_floor_id"])
            self.assertIn("y≈", snap["player_floor"])
            self.assertIn("y≈", snap["target_floor"])
            # after dropping onto the target floor the bot attacks
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.update_player(x=220.0, y=400.0)
            svc.input.actions.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.state_name, "Attacking")
            self.assertEqual(st.target_id, 50)
            snap = svc.snapshot()["navigation"]
            self.assertTrue(snap["same_floor"])
            self.assertEqual(snap["player_floor_id"], snap["target_floor_id"])
        finally:
            svc.bot_running = False
            svc.combat._clear_nav()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_auto_focus_controller(self) -> None:
        svc = self.svc
        svc.apply_config("bot", {"bot": {"auto_focus": True}})
        svc.bot_running = True
        fake_win = unittest.mock.MagicMock()
        fake_win.hwnd = 1234
        focus_calls = []
        fake_win.focus_game_window.side_effect = lambda: (focus_calls.append(1), True)[1]
        try:
            with unittest.mock.patch.object(svc.ctx, "simulate", False), \
                    unittest.mock.patch.object(svc.ctx, "window", fake_win), \
                    unittest.mock.patch.object(svc.autofocus, "_app_in_front", return_value=False), \
                    unittest.mock.patch("app.game.controllers.u.IS_WINDOWS", True), \
                    unittest.mock.patch("app.game.controllers.u.user32") as u32:
                u32.GetForegroundWindow.return_value = 999
                u32.IsWindow.return_value = True
                u32.IsWindowVisible.return_value = True
                u32.IsChild.return_value = False
                svc.autofocus._last_attempt = 0.0
                svc.autofocus._tick()
                self.assertEqual(len(focus_calls), 1)
                # already focused -> no new focus call
                u32.GetForegroundWindow.return_value = 1234
                svc.autofocus._last_attempt = 0.0
                svc.autofocus._tick()
                self.assertEqual(len(focus_calls), 1)
                # toggle off -> no focus even when unfocused
                svc.apply_config("bot", {"bot": {"auto_focus": False}})
                u32.GetForegroundWindow.return_value = 999
                svc.autofocus._last_attempt = 0.0
                svc.autofocus._tick()
                self.assertEqual(len(focus_calls), 1)
        finally:
            svc.apply_config("bot", {"bot": {"auto_focus": True}})
            svc.bot_running = False

    def test_combat_attacks_monster_met_on_the_way(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "target_mode": 0,  # legacy value is normalised to Smart
            "enable_jump": True, "double_jump": True, "auto_attack": True,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        far = MonsterInfo(id=1, name="Quái tầng trên", hp=0, max_hp=0,
                          x=100.0, y=16.0, alive=True, monster_type=11369, slot=1)
        near = MonsterInfo(id=2, name="Quái gần", hp=0, max_hp=0,
                           x=150.0, y=336.0, alive=True, monster_type=11369, slot=2)
        svc.state.set_monsters([far, near])
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100, direction=1)
        svc.bot_running = True
        try:
            svc.input.actions.clear()
            svc.combat._tick()
            st = svc.state.get().player
            self.assertEqual(st.target_id, 2)  # attacks the monster it meets
            self.assertEqual(st.state_name, "Attacking")
        finally:
            svc.bot_running = False
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_smart_target_switches_and_faces_side_with_more_monsters(self) -> None:
        from app.game.state import MonsterInfo
        svc = self.svc
        svc.ingest_map_binary("nav_test", build_nav_map(), select=True)
        svc.apply_config("bot", {"bot": {
            "auto_attack": True, "enable_jump": False, "target_mode": 2,
            "smart_x_threshold": 100,
            "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 500, "working_max_y": 500,
            "attack_range": 200, "min_range": 100, "monster_filter": 0,
        }, "skills": []})
        right = MonsterInfo(id=1, name="right", hp=0, max_hp=0,
                            x=160.0, y=336.0, alive=True, monster_type=11369, slot=1)
        left_a = MonsterInfo(id=2, name="left-a", hp=0, max_hp=0,
                             x=70.0, y=336.0, alive=True, monster_type=11369, slot=2)
        left_b = MonsterInfo(id=3, name="left-b", hp=0, max_hp=0,
                             x=60.0, y=336.0, alive=True, monster_type=11369, slot=3)
        fly_a = MonsterInfo(id=4, name="fly-a", hp=0, max_hp=0,
                            x=70.0, y=300.0, alive=True, is_fly=True, monster_type=11369, slot=4)
        fly_b = MonsterInfo(id=5, name="fly-b", hp=0, max_hp=0,
                            x=60.0, y=300.0, alive=True, is_fly=True, monster_type=11369, slot=5)
        svc.state.update_player(x=100.0, y=336.0, hp=100, max_hp=100, direction=1)
        svc.bot_running = True
        try:
            svc.state.set_monsters([right])
            svc.combat._clear_target_lock()
            svc.input.actions.clear()
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 1)
            # Two FLYING monsters on the left must not count toward the
            # majority side -> keep facing/attacking the walking target.
            svc.state.set_monsters([right, fly_a, fly_b])
            svc.state.update_player(direction=1)
            svc.combat._tick()
            self.assertEqual(svc.state.get().player.target_id, 1)
            self.assertEqual(svc.state.get().player.direction, 1)
            # Two left walking monsters appear inside +/-100 vs one on the
            # right: the majority side flips -> drop locked target, face left.
            svc.state.update_player(direction=1)
            svc.state.set_monsters([right, left_a, left_b])
            svc.input.actions.clear()
            svc.combat._tick()
            p = svc.state.get().player
            self.assertEqual(p.target_id, 2)  # nearest monster on majority side
            self.assertEqual(p.direction, -1)
            keys = [a["vk"] for a in svc.input.actions if a["action"] == "key_down"]
            self.assertIn(0x25, keys)  # facing tap left
        finally:
            svc.bot_running = False
            svc.combat._clear_target_lock()
            svc.combat._stop()
            svc.state.set_monsters([])
            svc.input.release_all_keys()

    def test_raw_packets_special_events(self) -> None:
        svc = self.svc
        nested = build_raw_frame(0x42, b"\x00") + build_raw_frame(0x73D, b"\x01\x02")
        batch = build_batch(nested)
        pkts = svc.ingest_raw_packets(batch, "server")
        self.assertEqual([p["opcode"] for p in pkts], [0x42, 0x73D])
        self.assertEqual(pkts[0]["event"], "game_entered")
        self.assertEqual(pkts[1]["event"], "captcha")
        self.assertTrue(svc.coordinator.snapshot()["captcha_pending"])
        self.assertEqual(svc.packet_decoder.stats["batches"], 1)
        self.assertEqual(svc.packet_decoder.stats["nested"], 2)


# ---------------------------------------------------------------------------
# API endpoints for maps / ingestion
# ---------------------------------------------------------------------------

class MapApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.api.server import ApiServer
        from app.services.application import ApplicationService
        cls.tmp = Path(tempfile.mkdtemp(prefix="goc_map_api_"))
        # no simulator thread started -> game state is controlled by the test via ingest
        cls.service = ApplicationService(root=cls.tmp, simulate=True, log_level=40, console_log=False)
        cls.server = ApiServer(cls.service, host="127.0.0.1", port=0, token="test-token")
        cls.server.start_background()
        cls.base = cls.server.url
        time.sleep(0.2)
        cls.raw_map = build_synthetic_map()
        cls.gz_map = gzip.compress(cls.raw_map)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.server.shutdown()
        finally:
            cls.service.shutdown()
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = "test-token"):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Type", "").startswith("application/json"):
                    return resp.status, json.loads(raw.decode("utf-8"))
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_map_ingest_metadata_image_and_auth(self) -> None:
        # image requires auth unless ?token= is supplied
        st, _ = self._req("GET", "/api/map/demo/image", token=None)
        self.assertEqual(st, 401)
        # ingest gzip map binary base64
        b64 = base64.b64encode(self.gz_map).decode()
        st, obj = self._req("POST", "/api/map/demo/ingest", {"data": b64, "encoding": "base64"})
        self.assertEqual(st, 200, obj)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["map"]["key"], "demo")
        self.assertTrue(obj["map"]["available"])
        # maps listing includes ingested map and current state map
        st, obj = self._req("GET", "/api/maps")
        self.assertEqual(st, 200)
        self.assertIn("demo", obj["maps"])
        self.assertEqual(obj["current"], "demo")
        # metadata loads decoded platforms
        st, obj = self._req("GET", "/api/map/demo")
        self.assertEqual(st, 200)
        self.assertEqual((obj["width"], obj["height"]), (4, 3))
        self.assertEqual(len(obj["platforms"]), 1)
        self.assertEqual(obj["image_url"], "/api/map/demo/image")
        # image available with query token for <img> tags
        st, raw = self._req("GET", "/api/map/demo/image?token=test-token", token=None)
        self.assertEqual(st, 200)
        self.assertTrue(raw.startswith(PNG_SIG))
        # unknown map -> 404
        st, obj = self._req("GET", "/api/map/no_such_map")
        self.assertEqual(st, 404)

    def test_ingest_goc_frames_and_raw_packets_via_api(self) -> None:
        gs = build_game_state_frame(hp=654, mp=321, x=700.0, y=936.0)
        mu = build_monster_update_frame(id=1201, name="Quỷ", x=750, y=930, hp=200, max_hp=300)
        frames = [gs.hex(), {"base64": base64.b64encode(mu).decode()}]
        st, obj = self._req("POST", "/api/ingest/goc", {"frames": frames})
        self.assertEqual(st, 200, obj)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["count"], 2)
        self.assertTrue(all(r["applied"] for r in obj["results"]))
        st, snap = self._req("GET", "/api/state")
        self.assertEqual(snap["state"]["player"]["hp"], 654)
        self.assertEqual(snap["state"]["player"]["mp"], 321)
        self.assertEqual(snap["state"]["player"]["x"], 700.0)
        ids = {m["id"]: m for m in snap["state"]["monsters"]}
        self.assertIn(1201, ids)
        self.assertEqual(ids[1201]["name"], "Quỷ")
        self.assertEqual(ids[1201]["hp"], 200)

        # map binary frame via ingest (hex)
        map_frame = build_map_binary_frame("api_map", self.raw_map)
        st, obj = self._req("POST", "/api/ingest/goc", {"frame": map_frame.hex()})
        self.assertEqual(st, 200, obj)
        self.assertTrue(obj["results"][0]["applied"])
        self.assertEqual(obj["results"][0]["key"], "api_map")
        st, snap = self._req("GET", "/api/state")
        self.assertEqual(snap["state"]["map_key"], "api_map")
        self.assertTrue(snap["map"]["available"])
        self.assertEqual(snap["map"]["width"], 4)
        st, obj = self._req("GET", "/api/map/api_map")
        self.assertEqual(st, 200)
        # raw framed game packet (batch containing map-load success 0x42)
        batch = build_batch(build_raw_frame(0x42, b"\x00"))
        st, obj = self._req("POST", "/api/ingest/raw", {"data": batch.hex(), "direction": "server"})
        self.assertEqual(st, 200, obj)
        self.assertEqual(obj["count"], 1)
        self.assertEqual(obj["packets"][0]["event"], "game_entered")
        st, net = self._req("GET", "/api/network")
        self.assertEqual(st, 200)
        self.assertFalse(net["capture_running"])
        self.assertGreaterEqual(net["ingest"]["raw_packets"], 1)

    def test_capture_stop_when_not_running(self) -> None:
        st, obj = self._req("POST", "/api/capture/stop", {})
        self.assertEqual(st, 200)
        self.assertFalse(obj["running"])


if __name__ == "__main__":
    unittest.main()
