"""Decoder for the live Ghost Online VTC game protocol (observed via Npcap).

The live client/server speaks a simple little-endian framing on both TCP 15101
and UDP 15199:

    u16 magic = 0x0105
    u16 opcode
    u16 length            (total frame length including this 6-byte header)

TCP server -> client direct frames carry opcode 0x0038, length 96 (entity
update for one of 32 map slots, sent round-robin ~8/s).  Batch frames use the
outer 6-byte header opcode 0x81 (length+12) and wrap a nested frame at offset
13 (handled by :mod:`app.net.game_packet_decoder`).

Entity update (op 0x0038, 96 bytes) fields observed live (current game build):
    +12       state     0 idle, 1 moving, 2 flying/destination move,
                        3/6/7 combat states, 9 = slot cleared
    +16..19   slot      u32 spawn entry index (0..N-1 in the map .prj)
    +24       flags/direction byte
    +28..31   float     animation/speed-ish value (0 when idle)
    +32..33   u16       world X (same coordinate space as .map * 32)
    +34..35   u16       world Y
    (state 2 uses a different position layout: current X/Y at +20/+22 and
     previous X/Y at +32/+34)
    +40..43   float     extra value
    +56..59   float     extra value
    +64..67   u32       monster current HP (low word is not a template id!)
    +88..91   u32       entity uid
    +92..95   u32       entity kind
The monster template/species is NOT carried in this frame: it is fixed by
the current map's spawn table (data/Project/<map>.prj, entry index == slot),
resolved by :mod:`app.game.monster_data`.
State 9 reuses the same 96-byte size but a different field layout; only the
slot at +16 is used (it clears the slot).

UDP client -> server frames (plaintext):
    op 0x0027 (48 bytes): player position, float X at +16, float Y at +20,
                          movement float at +24, facing byte at +28
                          (0x01 = right, 0xff = left)
    op 0x002a (40 bytes): jump/action position, float X at +20, float Y at +24
Other UDP opcodes (0x002b skill, 0x002c, 0x002d status, 0x010d effect) are
ignored for map/state rendering.
"""
from __future__ import annotations

import struct
from typing import Any, Optional

from ..game.monster_data import EMBEDDED_MONSTER_NAMES, monster_name

MAGIC = 0x0105
OP_ENTITY_UPDATE = 0x0038
OP_HPMP_UPDATE = 0x0051
OP_PLAYER_POS_27 = 0x0027
OP_PLAYER_POS_2A = 0x002A
ENTITY_STATE_IDLE = 0
ENTITY_STATE_MOVING = 1
ENTITY_STATE_FLY = 2
ENTITY_STATE_CLEAR = 9
ENTITY_FRAME_LEN = 96

# Compatibility export: 7-digit monster template id -> Vietnamese name
# (e.g. 1005601 = NgạQuỷ, 1014603 = YabiTrắng).
MONSTER_NAMES: dict[int, str] = EMBEDDED_MONSTER_NAMES


def is_live_frame(data: bytes) -> bool:
    """True when *data* starts with the live game protocol magic 0x0105."""
    return len(data) >= 6 and data[0] == 0x05 and data[1] == 0x01


def _u16(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0]


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def _f32(data: bytes, off: int) -> float:
    return struct.unpack_from("<f", data, off)[0]


def decode_live_frame(data: bytes) -> Optional[dict[str, Any]]:
    """Decode one live TCP frame (direct or nested inside an 0x81 batch)."""
    if not is_live_frame(data):
        return None
    opcode = _u16(data, 2)
    length = _u16(data, 4)
    out: dict[str, Any] = {"type": "live_packet", "opcode": opcode, "length": length,
                           "size": len(data)}
    if opcode == OP_ENTITY_UPDATE and len(data) >= ENTITY_FRAME_LEN:
        ent = decode_entity_update(data)
        if ent is not None:
            out.update(ent)
    elif opcode == OP_HPMP_UPDATE:
        hpmp = decode_hpmp_update(data)
        if hpmp is not None:
            out.update(hpmp)
    return out


def decode_hpmp_update(data: bytes) -> Optional[dict[str, Any]]:
    """Decode opcode 0x0051 HP/MP update (24 bytes, usually nested in 0x81 batch).

    Layout: header 6 bytes, u16 sub@6, bytes@8..11 (last byte is a subtype/flags:
    0x0b -> HP+MP valid, 0x04 -> HP only), u32 hp@12, u32 mp@16, const tail@20.
    """
    if len(data) < 24:
        return None
    hp = _u32(data, 12)
    mp_raw = _u32(data, 16)
    # In the 0x04 subtype MP field holds unrelated packed data (huge value).
    mp = mp_raw if 0 <= mp_raw <= 1_000_000 else None
    if hp < 0 or hp > 100_000_000:
        return None
    return {
        "kind": "hpmp_update",
        "hp": hp,
        "mp": mp,
        "subtype": data[11],
        "raw_mp": mp_raw,
    }


def decode_entity_update(data: bytes) -> Optional[dict[str, Any]]:
    """Decode a 96-byte opcode 0x0038 entity update/clear frame."""
    if len(data) < ENTITY_FRAME_LEN:
        return None
    state = data[12]
    slot = _u32(data, 16)
    if state == ENTITY_STATE_CLEAR:
        return {"kind": "entity_clear", "slot": slot, "state": state,
                "x": float(_u16(data, 32)), "y": float(_u16(data, 34))}
    if state == ENTITY_STATE_FLY:
        # Flying/destination move layout: current position at +20, previous
        # position at +32 (u16 little-endian x/y pairs).
        x = float(_u16(data, 20))
        y = float(_u16(data, 22))
        prev_x, prev_y = float(_u16(data, 32)), float(_u16(data, 34))
        is_fly = True
    else:
        x = float(_u16(data, 32))
        y = float(_u16(data, 34))
        prev_x = prev_y = None
        is_fly = False
    return {
        "kind": "entity_update",
        "slot": slot,
        "state": state,
        "x": x,
        "y": y,
        "prev_x": prev_x,
        "prev_y": prev_y,
        "is_fly_state": is_fly,
        "flags": data[24],
        "speed": round(_f32(data, 28), 4),
        "extra40": round(_f32(data, 40), 4),
        "extra56": round(_f32(data, 56), 4),
        "hp": _u32(data, 64),
        "uid": _u32(data, 88),
        "entity_kind": _u32(data, 92),
    }


def decode_live_udp(data: bytes) -> Optional[dict[str, Any]]:
    """Decode a live UDP frame from the game client (player position updates)."""
    if not is_live_frame(data):
        return None
    opcode = _u16(data, 2)
    length = _u16(data, 4)
    if opcode == OP_PLAYER_POS_27 and len(data) >= 30:
        x = _f32(data, 16)
        y = _f32(data, 20)
        moving_val = _f32(data, 24)
        face = data[28]
        return {
            "kind": "player_position", "opcode": opcode, "length": length,
            "x": round(x, 3), "y": round(y, 3),
            "moving": moving_val > 0.0001,
            "direction": 1 if face != 0xFF else -1,
            "source": "udp:0027",
        }
    if opcode == OP_PLAYER_POS_2A and len(data) >= 28:
        x = _f32(data, 20)
        y = _f32(data, 24)
        return {
            "kind": "player_position", "opcode": opcode, "length": length,
            "x": round(x, 3), "y": round(y, 3),
            "moving": True, "direction": None,
            "source": "udp:002a",
        }
    return {"kind": "udp_other", "opcode": opcode, "length": length, "size": len(data)}
