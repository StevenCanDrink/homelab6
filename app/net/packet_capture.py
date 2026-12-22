"""Optional game packet capture via Npcap (wpcap.dll) using ctypes.

This replaces GhostCore::PacketCapture/pcap for the local build.  It enumerates
Npcap devices, opens an adapter, applies a BPF filter, parses Ethernet/IPv4/
TCP/UDP, reassembles TCP streams per flow and emits structured packets
(:class:`PacketInfo`) to ``on_packet`` (plus raw payloads to ``on_payload``).
The emitted frames feed :class:`app.net.game_packet_decoder.GamePacketDecoder`
which implements the raw game framing recovered from GhostCore.
"""
from __future__ import annotations

import ctypes
import logging
import socket
import struct
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from ..core.threads import StoppableThread

log = logging.getLogger("goc.capture.net")

PCAP_ERRBUF_SIZE = 256
PCAP_NETMASK_UNKNOWN = 0xFFFFFFFF

# Ghost Online game server ports observed on the live client / typical VTC range.
DEFAULT_GAME_PORTS = tuple(range(15000, 16001))


@dataclass
class PacketInfo:
    direction: str          # "client" (game -> server), "server" (server -> game) or "udp"
    src: str
    dst: str
    sport: int
    dport: int
    proto: str              # "TCP" | "UDP"
    seq: int = 0
    flags: int = 0
    payload: bytes = b""
    length: int = 0

    @property
    def flow(self) -> tuple[str, int, str, int, str]:
        return (self.src, self.sport, self.dst, self.dport, self.proto)


def classify_direction(sport: int, dport: int, server_ports: Optional[Iterable[int]] = None) -> str:
    """Guess whether a TCP packet is client->server or server->client."""
    ports = set(server_ports or ())
    if sport in ports:
        return "server"
    if dport in ports:
        return "client"
    in_game_range = lambda p: 15000 <= p <= 16000  # noqa: E731
    if in_game_range(dport):
        return "client"
    if in_game_range(sport):
        return "server"
    # fallback: the listening side usually has the smaller port number
    return "client" if dport < sport else "server"


class TcpReassembler:
    """Minimal per-flow TCP stream reassembler (sequence-number ordered)."""

    def __init__(self, max_flows: int = 64) -> None:
        self.max_flows = max_flows
        self._flows: dict[tuple, dict] = {}

    def clear(self) -> None:
        self._flows.clear()

    def feed(self, info: PacketInfo) -> bytes:
        if info.proto != "TCP":
            return info.payload
        key = info.flow
        payload = info.payload or b""
        if info.flags & 0x04:  # RST
            self._flows.pop(key, None)
            return b""
        if info.flags & 0x02:  # SYN starts a new sequence space
            self._flows[key] = {"next_seq": (info.seq + 1) & 0xFFFFFFFF}
            if not payload:
                return b""
        st = self._flows.get(key)
        if st is None:
            if len(self._flows) >= self.max_flows:
                self._flows.pop(next(iter(self._flows)))
            st = {"next_seq": info.seq}
            self._flows[key] = st
        if not payload:
            return b""
        seq = info.seq & 0xFFFFFFFF
        expected = st["next_seq"] & 0xFFFFFFFF
        if seq == expected:
            st["next_seq"] = (seq + len(payload)) & 0xFFFFFFFF
            return payload
        diff = ((seq - expected + 0x80000000) & 0xFFFFFFFF) - 0x80000000
        if diff < 0:  # retransmission / overlap
            overlap = -diff
            if overlap >= len(payload):
                return b""
            st["next_seq"] = (seq + len(payload)) & 0xFFFFFFFF
            return payload[overlap:]
        # gap (packet loss): resynchronise and forward the new bytes
        st["next_seq"] = (seq + len(payload)) & 0xFFFFFFFF
        return payload


def parse_ethernet_packet(pkt: bytes, server_ports: Optional[Iterable[int]] = None) -> Optional[PacketInfo]:
    """Parse an Ethernet frame (IPv4 TCP/UDP) into a :class:`PacketInfo`."""
    if len(pkt) < 34:
        return None
    eth_type = int.from_bytes(pkt[12:14], "big")
    off = 14
    if eth_type == 0x8100 and len(pkt) >= 18:  # VLAN
        eth_type = int.from_bytes(pkt[16:18], "big")
        off = 18
    if eth_type != 0x0800:
        return None
    ip = pkt[off:]
    if len(ip) < 20:
        return None
    ihl = (ip[0] & 0x0F) * 4
    if ihl < 20 or len(ip) < ihl:
        return None
    total_len = int.from_bytes(ip[2:4], "big") or len(ip)
    proto = ip[9]
    src = ".".join(str(b) for b in ip[12:16])
    dst = ".".join(str(b) for b in ip[16:20])
    transport = ip[ihl:max(ihl, min(len(ip), total_len))]
    if proto == 6 and len(transport) >= 20:  # TCP
        doff = (transport[12] >> 4) * 4
        if doff < 20 or len(transport) < doff:
            return None
        sport, dport, seq = struct.unpack_from(">HHI", transport, 0)
        flags = transport[13]
        payload = bytes(transport[doff:])
        info = PacketInfo(
            direction=classify_direction(sport, dport, server_ports),
            src=src, dst=dst, sport=sport, dport=dport, proto="TCP",
            seq=seq, flags=flags, payload=payload, length=len(payload),
        )
        return info
    if proto == 17 and len(transport) >= 8:  # UDP
        sport, dport, ulen = struct.unpack_from(">HHH", transport, 0)
        payload = bytes(transport[8:ulen if 8 <= ulen <= len(transport) else len(transport)])
        return PacketInfo(
            direction="udp", src=src, dst=dst, sport=sport, dport=dport, proto="UDP",
            payload=payload, length=len(payload),
        )
    return None


class pcap_if_t(ctypes.Structure):
    pass


class pcap_addr_t(ctypes.Structure):
    pass


class sockaddr_t(ctypes.Structure):
    _fields_ = [("sa_family", ctypes.c_ushort), ("sa_data", ctypes.c_ubyte * 14)]


pcap_addr_t._fields_ = [
    ("next", ctypes.POINTER(pcap_addr_t)),
    ("addr", ctypes.POINTER(sockaddr_t)),
    ("netmask", ctypes.POINTER(sockaddr_t)),
    ("broadaddr", ctypes.POINTER(sockaddr_t)),
    ("dstaddr", ctypes.POINTER(sockaddr_t)),
]

pcap_if_t._fields_ = [
    ("next", ctypes.POINTER(pcap_if_t)),
    ("name", ctypes.c_char_p),
    ("description", ctypes.c_char_p),
    ("addresses", ctypes.POINTER(pcap_addr_t)),
    ("flags", ctypes.c_uint),
]


class bpf_program(ctypes.Structure):
    _fields_ = [("bf_len", ctypes.c_uint), ("bf_insns", ctypes.c_void_p)]


class timeval(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_long)]


class pcap_pkthdr(ctypes.Structure):
    _fields_ = [("ts", timeval), ("caplen", ctypes.c_uint), ("len", ctypes.c_uint)]


class NpcapLibrary:
    def __init__(self) -> None:
        self.ok = False
        self.dll = None
        try:
            self.dll = ctypes.WinDLL("wpcap.dll")
        except OSError:
            return
        d = self.dll
        d.pcap_findalldevs.argtypes = [ctypes.POINTER(ctypes.POINTER(pcap_if_t)), ctypes.c_char_p]
        d.pcap_findalldevs.restype = ctypes.c_int
        d.pcap_freealldevs.argtypes = [ctypes.POINTER(pcap_if_t)]
        d.pcap_open_live.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
        d.pcap_open_live.restype = ctypes.c_void_p
        d.pcap_compile.argtypes = [ctypes.c_void_p, ctypes.POINTER(bpf_program), ctypes.c_char_p, ctypes.c_int, ctypes.c_uint]
        d.pcap_compile.restype = ctypes.c_int
        d.pcap_setfilter.argtypes = [ctypes.c_void_p, ctypes.POINTER(bpf_program)]
        d.pcap_setfilter.restype = ctypes.c_int
        d.pcap_freecode.argtypes = [ctypes.POINTER(bpf_program)]
        d.pcap_next_ex.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(pcap_pkthdr)),
                                   ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte))]
        d.pcap_next_ex.restype = ctypes.c_int
        d.pcap_close.argtypes = [ctypes.c_void_p]
        d.pcap_geterr.argtypes = [ctypes.c_void_p]
        d.pcap_geterr.restype = ctypes.c_char_p
        self.ok = True

    def find_devices(self) -> list[dict]:
        if not self.ok:
            return []
        out: list[dict] = []
        alldevs = ctypes.POINTER(pcap_if_t)()
        errbuf = ctypes.create_string_buffer(PCAP_ERRBUF_SIZE)
        if self.dll.pcap_findalldevs(ctypes.byref(alldevs), errbuf) != 0:
            return []
        try:
            dev = alldevs
            while dev:
                d = dev.contents
                ips: list[str] = []
                addr = d.addresses
                while addr:
                    a = addr.contents
                    if a.addr and a.addr.contents.sa_family == 2:  # AF_INET
                        sd = bytes(a.addr.contents.sa_data)
                        ips.append(".".join(str(b) for b in sd[2:6]))
                    addr = a.next
                out.append({"name": (d.name or b"").decode(errors="replace"),
                            "description": (d.description or b"").decode(errors="replace"),
                            "ips": ips})
                dev = d.next
        finally:
            self.dll.pcap_freealldevs(alldevs)
        return out


def check_npcap_service() -> tuple[bool, str]:
    try:
        res = subprocess.run(["sc", "query", "npcap"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (res.stdout or "") + (res.stderr or "")
        running = "RUNNING" in out.upper()
        return running, out.strip()
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


class PacketCapture(StoppableThread):
    """Npcap sniffer emitting reassembled TCP/UDP payloads and structured packets."""

    def __init__(self, on_payload: Optional[Callable[[bytes, str], None]] = None,
                 on_packet: Optional[Callable[[PacketInfo], None]] = None,
                 server_ports: Optional[Iterable[int]] = None) -> None:
        super().__init__("packet-capture")
        self.on_payload = on_payload
        self.on_packet = on_packet
        self.server_ports = set(server_ports) if server_ports is not None else set()
        self.reassembler = TcpReassembler()
        self.lib = NpcapLibrary()
        self.handle: Optional[int] = None
        self.device: Optional[str] = None
        self.bpf_filter: str = ""
        self._state_lock = threading.RLock()
        self.payloads = 0
        self.total_packets = 0
        self.started_ok = False
        self.direction_counts = {"client": 0, "server": 0, "udp": 0}

    def list_interfaces(self) -> list[dict]:
        return self.lib.find_devices()

    @staticmethod
    def local_ip_for(remote: str = "8.8.8.8") -> str:
        """Local IPv4 used by the default route (no packet is sent for UDP connect)."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((remote, 80))
                return s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            return ""

    def find_interface_by_ip(self, ip: str) -> Optional[str]:
        """Choose the Npcap adapter holding *ip* (or the default-route adapter)."""
        devices = self.list_interfaces()
        if not devices:
            return None
        if ip:
            for d in devices:
                if ip in d.get("ips", []) or ip in d.get("name", "") or ip in d.get("description", ""):
                    return d["name"]
        # pick the adapter that owns the default-route address
        route_ip = self.local_ip_for()
        if route_ip:
            for d in devices:
                if route_ip in d.get("ips", []):
                    return d["name"]
        # otherwise first non-loopback adapter with a usable IPv4 address
        for d in devices:
            ips = d.get("ips", [])
            if d.get("name") == r"\Device\NPF_Loopback":
                continue
            if any(not x.startswith("169.254.") for x in ips):
                return d["name"]
        return devices[0]["name"]

    def open(self, device: str | None = None, bpf: str = "") -> bool:
        if not self.lib.ok:
            self.log.warning("wpcap.dll not found (Npcap not installed)")
            return False
        self.device = device or self.find_interface_by_ip("")
        if not self.device:
            self.log.warning("No Npcap interface available")
            return False
        errbuf = ctypes.create_string_buffer(PCAP_ERRBUF_SIZE)
        handle = self.lib.dll.pcap_open_live(self.device.encode(), 65535, 1, 20, errbuf)
        if not handle:
            self.log.warning("pcap_open_live failed: %s", errbuf.value.decode(errors="replace"))
            return False
        self.handle = int(handle)
        if bpf:
            self.set_filter(bpf)
        self.log.info("Initialized network capture on: %s", self.device)
        return True

    def set_filter(self, bpf: str) -> bool:
        if not self.handle or not self.lib.ok:
            return False
        prog = bpf_program()
        rc = self.lib.dll.pcap_compile(self.handle, ctypes.byref(prog), bpf.encode(), 1, PCAP_NETMASK_UNKNOWN)
        if rc != 0:
            self.log.warning("Failed to compile BPF filter: %s", bpf)
            return False
        rc = self.lib.dll.pcap_setfilter(self.handle, ctypes.byref(prog))
        self.lib.dll.pcap_freecode(ctypes.byref(prog))
        if rc != 0:
            self.log.warning("Failed to set BPF filter")
            return False
        self.bpf_filter = bpf
        self.log.info("Setting BPF filter: %s", bpf)
        return True

    def close(self) -> None:
        with self._state_lock:
            if self.handle and self.lib.ok:
                self.lib.dll.pcap_close(self.handle)
            self.handle = None

    def loop(self) -> None:
        if not self.handle:
            return
        self.started_ok = True
        hdr = ctypes.POINTER(pcap_pkthdr)()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        while not self.stop_requested() and self.handle:
            rc = self.lib.dll.pcap_next_ex(self.handle, ctypes.byref(hdr), ctypes.byref(data))
            if rc == 0:
                time.sleep(0.005)
                continue
            if rc < 0:
                break
            self.total_packets += 1
            pkt = ctypes.string_at(data, hdr.contents.caplen)
            info = parse_ethernet_packet(pkt, self.server_ports)
            if info is None or not info.payload:
                continue
            if info.proto == "TCP":
                payload = self.reassembler.feed(info)
                if not payload:
                    continue
                info.payload = payload
                info.length = len(payload)
            self.payloads += 1
            self.direction_counts[info.direction] = self.direction_counts.get(info.direction, 0) + 1
            if self.on_packet is not None:
                try:
                    self.on_packet(info)
                except Exception as exc:  # noqa: BLE001
                    self.log.debug("on_packet error: %s", exc)
            if self.on_payload is not None:
                try:
                    self.on_payload(info.payload, info.direction)
                except Exception as exc:  # noqa: BLE001
                    self.log.debug("on_payload error: %s", exc)
        self.close()
        self.log.info("Stopped packet capture")


def _extract_payload(pkt: bytes) -> bytes:
    """Extract IPv4 TCP/UDP payload from an Ethernet frame (best effort)."""
    info = parse_ethernet_packet(pkt)
    return info.payload if info is not None else b""
