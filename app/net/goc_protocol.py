"""Decoder for the GoC ProtocolHandler logical message stream.

Formats transcribed from GhostCore.dll ``ProtocolHandler::ProcessIncoming``
(RVA 0x5AA10), ``DecodeGameState`` (0x5E840), ``DecodeMonsterUpdate`` (0x5F400),
``DecodeMapBinaryData`` (0x604B0), ``DecodeMapSegmentData`` (0x5FD80) etc.

Logical message frame layout: ``[u8 type][fields...]`` (no outer length; the
transport message boundaries come from ReadMessage).  GoC message types used
here:

    type 17  (0x11) GameStateInfo (player + nearby monster entries)
    type 22  (0x16) MonsterUpdate (MonsterInfo)
    type 23  (0x17) ResponseDialog (responseID)
    type 97  (0x61) MapBinaryData (map key + gzip/raw .map binary)
    type 64  (0x40) MapSegmentData (ground/platform segments)
    type 65  (0x41) MapPathData (raw kept, layout not fully recovered)
    type 98  (0x62) PlayerChat (channel + sender + name + message)
    type 106 (0x6A) WarpGateAreas
    type 112 (0x70) PartyInviteReq (inviter sessionID + name)
    type 114 (0x72) PartyLeave (sessionID)
    type 115 (0x73) PartyDisband
    type 116 (0x74) PartyUpdate (party sessionID + member list)
    type 117 (0x75) PartyHPUpdate (sessionID + HP/MP ints)

Fields are read little-endian.  All decoders validate lengths and never raise
on truncated input (they return ``None`` instead).
"""
from __future__ import annotations

import struct
from typing import Any, Optional

from ..game.map_decoder import MapFormatError, parse_go_frame_map_binary

MSG_GAME_STATE = 0x11
MSG_MONSTER_UPDATE = 0x16
MSG_RESPONSE_DIALOG = 0x17
MSG_MAP_SEGMENT = 0x40
MSG_MAP_PATH = 0x41
MSG_MAP_BINARY = 0x61
MSG_PLAYER_CHAT = 0x62
MSG_WARP_GATE_AREAS = 0x6A
MSG_PARTY_INVITE_REQ = 0x70
MSG_PARTY_LEAVE = 0x72
MSG_PARTY_DISBAND = 0x73
MSG_PARTY_UPDATE = 0x74
MSG_PARTY_HP_UPDATE = 0x75


def _i32(frame: bytes, off: int) -> int:
    return struct.unpack_from("<i", frame, off)[0]


def _u32(frame: bytes, off: int) -> int:
    return struct.unpack_from("<I", frame, off)[0]


def _u16(frame: bytes, off: int) -> int:
    return struct.unpack_from("<H", frame, off)[0]


def _f32(frame: bytes, off: int) -> float:
    return struct.unpack_from("<f", frame, off)[0]


def decode_game_state(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x11 — GameStateInfo (see GhostCore::DecodeGameState)."""
    if len(frame) < 0x2c:
        return None
    state = {
        "type": MSG_GAME_STATE,
        "session_id": _i32(frame, 1),
        "hp": _i32(frame, 5),
        "max_hp": _i32(frame, 9),
        "mp": _i32(frame, 0xD),
        "max_mp": _i32(frame, 0x11),
        "fury": _i32(frame, 0x15),
        "max_fury": _i32(frame, 0x19),
        "x": _f32(frame, 0x1D),
        "y": _f32(frame, 0x21),
        "is_moving": bool(frame[0x25]),
        "direction": struct.unpack_from("<b", frame, 0x26)[0],
        "avatar_state": struct.unpack_from("<b", frame, 0x27)[0],
        "avatar_duration": _u16(frame, 0x28),
        "monster_count": _u16(frame, 0x2A),
    }
    # nearby monster entries: each 29 bytes (7 x int32 + 1 byte flag)
    entries: list[dict[str, Any]] = []
    off = 0x2C
    for _ in range(state["monster_count"]):
        if off + 29 > len(frame):
            break
        vals = [struct.unpack_from("<i", frame, off + i * 4)[0] for i in range(7)]
        entries.append({
            "raw_ints": vals,
            "flag": frame[off + 0x1C],
            "x": vals[2],
            "y": vals[3],
        })
        off += 29
    state["monsters"] = entries
    # trailing fields present on complete frames
    if off < len(frame):
        state["extra_flag"] = frame[off]
    if off + 5 <= len(frame):
        state["extra_value"] = _i32(frame, off + 1)
    return state


def decode_monster_update(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x16 — MonsterUpdate (see GhostCore::DecodeMonsterUpdate)."""
    if len(frame) < 0x36:
        return None
    name_len = _u16(frame, 0x32)
    name_end = 0x34 + name_len
    if name_end > len(frame):
        return None
    name = frame[0x34:name_end].decode("utf-8", errors="replace")
    tail_int = _i32(frame, name_end) if name_end + 4 <= len(frame) else 0
    tail_u16 = _u16(frame, name_end + 4) if name_end + 6 <= len(frame) else 0
    # Struct offsets written by DecodeMonsterUpdate (output MonsterInfo):
    #   +0x00 frame[1]   +0x04 frame[5]   +0x08 frame[0x11] +0x0c frame[0x15]
    #   +0x10 frame[9]   +0x14 frame[0xd] +0x18 frame[0x19] +0x1c frame[0x1a]
    #   +0x20..+0x32 u16 fields at frame[0x1e..0x31]
    #   +0x38 std::string name,  +0x60 tail_int, +0x64 tail_u16, +0x67 flag
    raw = {
        "f00": _i32(frame, 1),
        "f04": _i32(frame, 5),
        "f10": _i32(frame, 9),
        "f14": _i32(frame, 0xD),
        "f08": _i32(frame, 0x11),
        "f0c": _i32(frame, 0x15),
        "f18": frame[0x19],
        "f1c": _i32(frame, 0x1A),
        "f20": _u16(frame, 0x1E), "f22": _u16(frame, 0x20),
        "f24": _u16(frame, 0x22), "f26": _u16(frame, 0x24),
        "f28": frame[0x26], "f29": frame[0x27],
        "f2a": _u16(frame, 0x28), "f2c": _u16(frame, 0x2A),
        "f2e": _u16(frame, 0x2C), "f30": _u16(frame, 0x2E),
        "f32": _u16(frame, 0x30),
        "tail_int": tail_int,
        "tail_u16": tail_u16,
    }
    # Best-effort mapping to the UI MonsterInfo (field order follows the GoC
    # struct layout: id, type, x, y, hp, max_hp, alive, ...).  Exposed alongside
    # the raw offsets so it can be re-mapped without touching the parser.
    # GhostCore sets the +0x67 boss flag from substring checks on the name.
    low = name.lower()
    is_boss = any(k in low for k in ("boss", "king", "vua", "chúa", "chua"))
    return {
        "type": MSG_MONSTER_UPDATE,
        "id": raw["f00"],
        "monster_type": raw["f04"],
        "x": raw["f08"],
        "y": raw["f0c"],
        "hp": raw["f10"],
        "max_hp": raw["f14"],
        "alive": raw["f18"] != 0,
        "name": name,
        "is_boss": is_boss,
        "raw": raw,
    }


def decode_map_binary_frame(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x61 — MapBinaryData: map key + compressed map binary."""
    try:
        key, data = parse_go_frame_map_binary(frame)
    except MapFormatError:
        return None
    return {"type": MSG_MAP_BINARY, "map_key": key, "data": data, "size": len(data)}


def decode_map_segment_frame(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x40 — MapSegmentData (map key + ground/platform segments)."""
    if len(frame) < 5:
        return None
    key_len = _u16(frame, 1)
    off = 3 + key_len
    if off + 2 > len(frame):
        return None
    key = frame[3:off].decode("utf-8", errors="replace")
    count = _u16(frame, off)
    off += 2
    segments: list[dict[str, Any]] = []
    for _ in range(count):
        if off + 0x1B > len(frame):
            break
        ints = [struct.unpack_from("<i", frame, off + i * 4)[0] for i in range(6)]
        flags = frame[off + 0x18]
        pt_count = _u16(frame, off + 0x19)
        off += 0x1B
        points: list[dict[str, Any]] = []
        for _p in range(pt_count):
            if off + 0x19 > len(frame):
                break
            p_ints = [struct.unpack_from("<i", frame, off + i * 4)[0] for i in range(6)]
            points.append({"raw_ints": p_ints, "byte": frame[off + 0x18]})
            off += 0x19
        segments.append({"raw_ints": ints, "flags": flags, "points": points})
    return {"type": MSG_MAP_SEGMENT, "map_key": key, "segments": segments}


def decode_response_dialog(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x17 — ResponseDialog (GhostCore DecodeResponseDialog): int32 id."""
    if len(frame) < 5:
        return None
    return {"type": MSG_RESPONSE_DIALOG, "response_id": _i32(frame, 1)}


def decode_player_chat(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x62 — PlayerChat (GhostCore DecodePlayerChat).

    layout: ``[u8 channel][i32 sessionID][u16 nameLen][name][u16 msgLen][msg]``
    """
    if len(frame) < 8:
        return None
    channel = frame[1]
    session_id = _i32(frame, 2)
    name_len = _u16(frame, 6)
    off = 8 + name_len
    if off + 2 > len(frame):
        return None
    name = frame[8:off].decode("utf-8", errors="replace")
    msg_len = _u16(frame, off)
    off += 2
    if off + msg_len > len(frame):
        return None
    message = frame[off:off + msg_len].decode("utf-8", errors="replace")
    return {"type": MSG_PLAYER_CHAT, "channel": channel,
            "session_id": session_id, "name": name, "message": message}


def decode_party_invite_req(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x70 — PartyInviteReq (GhostCore DecodePartyInviteReq).

    layout: ``[i32 sessionID][u16 nameLen][name]`` starting at frame[1].
    """
    if len(frame) < 7:
        return None
    session_id = _i32(frame, 1)
    name_len = _u16(frame, 5)
    if 7 + name_len > len(frame):
        return None
    name = frame[7:7 + name_len].decode("utf-8", errors="replace")
    return {"type": MSG_PARTY_INVITE_REQ, "session_id": session_id, "name": name}


def decode_party_leave(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x72 — PartyLeave (GhostCore DecodePartyLeave): int32 sessionID."""
    if len(frame) < 5:
        return None
    return {"type": MSG_PARTY_LEAVE, "session_id": _i32(frame, 1)}


def decode_party_disband(frame: bytes) -> dict[str, Any]:
    """Type 0x73 — PartyDisband (no payload)."""
    return {"type": MSG_PARTY_DISBAND}


def decode_party_update(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x74 — PartyUpdate (GhostCore DecodePartyUpdate).

    layout: ``[i32 partySessionID][u16 memberCount]`` then per member
    ``[u8 slot][i32 sessionID][u16 level][u16 nameLen][name]``.
    """
    if len(frame) < 7:
        return None
    party_id = _i32(frame, 1)
    count = _u16(frame, 5)
    off = 7
    members: list[dict[str, Any]] = []
    for _ in range(count):
        if off + 9 > len(frame):
            return None
        slot = struct.unpack_from("<b", frame, off)[0]
        session_id = _i32(frame, off + 1)
        level = _u16(frame, off + 5)
        name_len = _u16(frame, off + 7)
        off += 9
        if off + name_len > len(frame):
            return None
        name = frame[off:off + name_len].decode("utf-8", errors="replace")
        off += name_len
        members.append({"slot": slot, "session_id": session_id,
                        "level": level, "name": name})
    return {"type": MSG_PARTY_UPDATE, "session_id": party_id, "members": members}


def decode_party_hp_update(frame: bytes) -> Optional[dict[str, Any]]:
    """Type 0x75 — PartyHPUpdate (GhostCore DecodePartyHPUpdate).

    Five little-endian int32 starting at frame[1].  The GhostCore caller maps
    info fields to the member struct as: hp=[9..12], max_hp=[5..8],
    mp=[17..20], max_mp=[13..16].
    """
    if len(frame) < 21:
        return None
    vals = [_i32(frame, 1 + i * 4) for i in range(5)]
    return {"type": MSG_PARTY_HP_UPDATE, "session_id": vals[0],
            "max_hp": vals[1], "hp": vals[2], "max_mp": vals[3], "mp": vals[4]}


def decode_generic(frame: bytes) -> dict[str, Any]:
    if not frame:
        return {"type": None, "data": b""}
    return {"type": frame[0], "data": frame[1:]}


DECODERS = {
    MSG_GAME_STATE: decode_game_state,
    MSG_MONSTER_UPDATE: decode_monster_update,
    MSG_RESPONSE_DIALOG: decode_response_dialog,
    MSG_MAP_BINARY: decode_map_binary_frame,
    MSG_MAP_SEGMENT: decode_map_segment_frame,
    MSG_PLAYER_CHAT: decode_player_chat,
    MSG_PARTY_INVITE_REQ: decode_party_invite_req,
    MSG_PARTY_LEAVE: decode_party_leave,
    MSG_PARTY_DISBAND: decode_party_disband,
    MSG_PARTY_UPDATE: decode_party_update,
    MSG_PARTY_HP_UPDATE: decode_party_hp_update,
}


def decode_goc_frame(frame: bytes) -> dict[str, Any]:
    """Decode one logical GoC message frame; unknown types return raw payload."""
    if not frame:
        return {"type": None}
    mtype = frame[0]
    fn = DECODERS.get(mtype)
    if fn is None:
        return decode_generic(frame)
    decoded = fn(frame)
    return decoded if decoded is not None else {"type": mtype, "error": "truncated frame",
                                                 "length": len(frame)}


def decode_hpmp_update(frame: bytes) -> Optional[dict[str, int]]:
    """DecodeHPMPUpdate payload: three little-endian int32 at [1..4], [5..8], [9..12]."""
    if len(frame) < 0xD:
        return None
    return {"a": _i32(frame, 1), "b": _i32(frame, 5), "c": _i32(frame, 9)}
