"""Raw game packet framing decoder (transcribed from GhostCore::PacketCapture).

GhostCore's ``PacketCapture::ProcessPacketStream`` (RVA 0x405E0) parses the raw
TCP streams of the Ghost Online client/server to:
  * extract ``GamePacket`` frames forwarded to the GoC server, and
  * detect the special sub-packets used by the client:
        opcode 0x14  -> character selected / channel switch
        opcode 0x38, 0x42, 0x51 -> login success / map load success group
        opcode 0x73D -> captcha
        opcode 0x5B  -> log message
  * recursively unwrap opcode 0x81 batch packets (which contain nested
    packets).

Outer frame header (6 bytes, little-endian)::

    u16 header   (0x0020 marks a client-side/XIGNCODE frame that GoC ignores)
    u16 opcode
    u16 length   total frame length, except opcode 0x81 -> length + 12

For opcode 0x81 the nested stream starts at offset 13 and has length-1 bytes.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field
from typing import Any

OPCODE_BATCH = 0x81
OPCODE_BATCH_SKIP_HEADER = 0x0020
BATCH_HEADER = 13
BATCH_OVERHEAD = 12

OPCODE_CHAR_SELECTED = 0x14
OPCODE_CHANNEL_SWITCH = 0x14
OPCODE_LOGIN_SUCCESS_1 = 0x38
OPCODE_MAP_LOAD_SUCCESS = 0x42
OPCODE_LOGIN_SUCCESS_2 = 0x51
OPCODE_LOG_PACKET = 0x5B
OPCODE_CAPTCHA = 0x73D
SKIP_OPCODES_FLAG = {0x2E, 0x31}


@dataclass
class GamePacket:
    header: int
    opcode: int
    direction: str = "server"
    timestamp: float = field(default_factory=time.time)
    data: bytes = b""

    def as_dict(self, max_bytes: int = 96) -> dict[str, Any]:
        return {
            "header": self.header,
            "opcode": self.opcode,
            "opcode_hex": f"0x{self.opcode:04X}",
            "direction": self.direction,
            "length": len(self.data),
            "data_hex": self.data[:max_bytes].hex(),
            "timestamp": self.timestamp,
        }


def special_event_for(opcode: int) -> str | None:
    """Map a game sub-opcode to the GoC PacketCapture callback it triggers."""
    if opcode == OPCODE_CAPTCHA:
        return "captcha"
    if opcode == OPCODE_CHAR_SELECTED:
        return "char_selected"
    if opcode == OPCODE_CHANNEL_SWITCH:
        return "char_selected"  # GoC uses 0x14 for both char-select and channel switch
    if opcode == OPCODE_MAP_LOAD_SUCCESS:
        return "game_entered"
    if opcode in (OPCODE_LOGIN_SUCCESS_1, OPCODE_LOGIN_SUCCESS_2):
        return "login_success"
    if opcode == OPCODE_LOG_PACKET:
        return "log_packet"
    return None


class GamePacketDecoder:
    """Incremental parser for the raw game TCP stream framing."""

    MAX_BUFFER = 2 * 1024 * 1024

    def __init__(self, logger=None) -> None:
        self.log = logger
        self._buffers: dict[str, bytearray] = {"server": bytearray(), "client": bytearray()}
        self.stats = {"frames": 0, "batches": 0, "nested": 0, "resync": 0, "dropped": 0}

    def reset(self, direction: str | None = None) -> None:
        if direction is None:
            for b in self._buffers.values():
                b.clear()
        else:
            self._buffers.get(direction, bytearray()).clear()

    def feed(self, data: bytes, direction: str = "server") -> list[GamePacket]:
        """Feed raw TCP payload bytes; returns all complete GamePackets decoded."""
        buf = self._buffers.setdefault(direction, bytearray())
        buf.extend(data)
        if len(buf) > self.MAX_BUFFER:
            del buf[: len(buf) - self.MAX_BUFFER]
            self.stats["dropped"] += 1
        packets: list[GamePacket] = []
        off = 0
        n = len(buf)
        while n - off >= 6:
            header, opcode, length = struct.unpack_from("<HHH", buf, off)
            if opcode == OPCODE_BATCH:
                frame_len = length + BATCH_OVERHEAD
            else:
                frame_len = length
            if length < 6 or frame_len < 6 or frame_len > self.MAX_BUFFER:
                # invalid length -> resync one byte
                off += 1
                self.stats["resync"] += 1
                continue
            if n - off < frame_len:
                break  # wait for more data
            frame = bytes(buf[off:off + frame_len])
            off += frame_len
            if opcode == OPCODE_BATCH:
                self.stats["batches"] += 1
                # GoC ignores client frames whose first word is 0x0020
                if header == OPCODE_BATCH_SKIP_HEADER:
                    continue
                if frame_len > BATCH_HEADER:
                    nested = frame[BATCH_HEADER:frame_len]
                    packets.extend(self._parse_nested(nested, direction))
                continue
            self.stats["frames"] += 1
            packets.append(GamePacket(header=header, opcode=opcode, direction=direction, data=frame))
        if off > 0:
            del buf[:off]
        return packets

    def _parse_nested(self, data: bytes, direction: str) -> list[GamePacket]:
        """Parse nested packets inside an opcode 0x81 batch.

        Each nested packet uses the same 6-byte header (header, opcode, length).
        Nested 0x81 frames are parsed recursively.
        """
        out: list[GamePacket] = []
        off = 0
        n = len(data)
        while n - off >= 6:
            header, opcode, length = struct.unpack_from("<HHH", data, off)
            if opcode == OPCODE_BATCH:
                frame_len = length + BATCH_OVERHEAD
            else:
                frame_len = length
            if length < 6 or frame_len < 6 or off + frame_len > n:
                break
            frame = data[off:off + frame_len]
            off += frame_len
            self.stats["nested"] += 1
            if opcode == OPCODE_BATCH:
                if header == OPCODE_BATCH_SKIP_HEADER:
                    continue
                if frame_len > BATCH_HEADER:
                    out.extend(self._parse_nested(frame[BATCH_HEADER:frame_len], direction))
                continue
            out.append(GamePacket(header=header, opcode=opcode, direction=direction, data=frame))
        return out


def decode_stream(stream: bytes, direction: str = "server") -> list[GamePacket]:
    """Convenience helper for one-shot decoding (tests / replay)."""
    return GamePacketDecoder().feed(stream, direction)


def build_batch(nested_packets: bytes, header: int = 0x0001, length_override: int | None = None) -> bytes:
    """Build an opcode 0x81 batch frame (used by tests and replay tooling)."""
    inner_len = len(nested_packets)
    length = length_override if length_override is not None else inner_len + 1
    prefix = bytes(13 - 6)  # batch header tail after the 6-byte common header
    return struct.pack("<HHH", header, OPCODE_BATCH, length) + prefix + nested_packets
