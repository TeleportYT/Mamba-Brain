"""Packet captures (.pcap, .pcapng) as text The Watcher can read: an overview, what looks wrong, the conversations,
and one line per packet.

Headers only: payload bytes are never decoded or kept in the text, because captures carry passwords and customer
data. DNS names are the one exception. Pure Python, tolerant of truncated packets (snaplen) and of files cut off
in the middle. ERSPAN, GRE and VXLAN (also ACI's iVXLAN) are opened, so a SPAN session from a leaf shows the inner
traffic."""

from __future__ import annotations

import ipaddress
import struct
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

MAGICS = {b"\xd4\xc3\xb2\xa1": ("<", 1e6), b"\xa1\xb2\xc3\xd4": (">", 1e6),
          b"\x4d\x3c\xb2\xa1": ("<", 1e9), b"\xa1\xb2\x3c\x4d": (">", 1e9)}
NG_MAGIC = b"\x0a\x0d\x0d\x0a"
MAX_PACKETS = 1_000_000  # analysed
MAX_LISTED = 50_000  # printed one by one
MAX_FLOWS = 200
MAX_ROWS = 25  # per kind of problem
COPY_S = 0.002  # the same packet again within this: the capture saw it twice (SPAN in both directions)
REORDER_S = 0.003

VXLAN_PORTS = {4789, 8472, 48879}
ETH = {0x88CC: "LLDP", 0x8809: "LACP", 0x8847: "MPLS", 0x888E: "802.1X", 0x8906: "FCoE", 0x8942: "ACI"}
IP_NAMES = {2: "IGMP", 4: "IP-in-IP", 50: "ESP", 51: "AH", 88: "EIGRP", 89: "OSPF", 103: "PIM", 112: "VRRP",
            132: "SCTP"}
UNREACH = {0: "network unreachable", 1: "host unreachable", 2: "protocol unreachable", 3: "port unreachable",
           4: "fragmentation needed", 9: "network prohibited", 10: "host prohibited",
           13: "administratively prohibited (a filter or firewall)"}
RCODE = {1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 5: "REFUSED"}
TCP_FLAGS = [(0x02, "SYN"), (0x10, "ACK"), (0x01, "FIN"), (0x04, "RST"), (0x08, "PSH"), (0x20, "URG")]


def is_capture(data: bytes) -> bool:
    return data[:4] in MAGICS or data[:4] == NG_MAGIC


# ---------------------------------------------------------------- reading --- #
def packets(data: bytes) -> Iterator[tuple[float, int, int, bytes]]:
    """(time, link type, original length, captured bytes). Stops quietly where a cut-off file ends."""
    if data[:4] == NG_MAGIC:
        yield from _packets_ng(data)
        return
    end, per_s = MAGICS[data[:4]]
    if len(data) < 24:
        return
    link = struct.unpack_from(end + "I", data, 20)[0] & 0xFFFF
    off = 24
    while off + 16 <= len(data):
        sec, frac, cap, orig = struct.unpack_from(end + "IIII", data, off)
        off += 16
        if off + cap > len(data):
            return
        yield sec + frac / per_s, link, orig, data[off:off + cap]
        off += cap


def _packets_ng(data: bytes) -> Iterator[tuple[float, int, int, bytes]]:
    off, end = 0, "<"
    ifaces: list[tuple[int, float]] = []  # (link type, ticks per second)
    while off + 12 <= len(data):
        if data[off:off + 4] == NG_MAGIC:
            end = "<" if data[off + 8:off + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            ifaces = []
        kind, size = struct.unpack_from(end + "II", data, off)
        if size < 12 or size % 4 or off + size > len(data):
            return
        body = data[off + 8:off + size - 4]
        if kind == 1 and len(body) >= 8:
            ifaces.append((struct.unpack_from(end + "H", body)[0], _tsresol(body[8:], end)))
        elif kind == 6 and len(body) >= 20:
            iface, hi, lo, cap, orig = struct.unpack_from(end + "IIIII", body)
            link, per_s = ifaces[iface] if iface < len(ifaces) else (1, 1e6)
            yield ((hi << 32) | lo) / per_s, link, orig, body[20:20 + cap]
        elif kind == 3 and len(body) >= 4:  # simple packet: no time
            orig = struct.unpack_from(end + "I", body)[0]
            yield 0.0, ifaces[0][0] if ifaces else 1, orig, body[4:4 + orig]
        off += size


def _tsresol(opts: bytes, end: str) -> float:
    off = 0
    while off + 4 <= len(opts):
        code, size = struct.unpack_from(end + "HH", opts, off)
        if code == 0:
            break
        if code == 9 and size >= 1 and off + 4 < len(opts):
            v = opts[off + 4]
            return float(2 ** (v & 0x7F)) if v & 0x80 else float(10 ** v)
        off += 4 + (size + 3 & ~3)
    return 1e6


# --------------------------------------------------------------- decoding --- #
@dataclass
class Pkt:
    src: str = ""
    dst: str = ""
    proto: str = "?"  # TCP | UDP | ICMP | ICMPv6 | ARP | ...
    sport: int = 0
    dport: int = 0
    flags: int = 0
    seq: int = 0
    ack: int = 0
    win: int = 0
    paylen: int = 0
    mss: int = 0
    ipid: int = 0
    vlan: list[int] = field(default_factory=list)
    tunnel: str = ""
    smac: str = ""
    info: str = ""
    icmp: tuple[int, int] | None = None
    icmp_id: tuple[int, int] = (0, 0)
    arp: tuple[int, str, str, str] | None = None  # op, sender ip, sender mac, target ip
    dns: tuple[int, bool, int, str] | None = None  # id, is answer, rcode, name


def _mac(b: bytes) -> str:
    return b.hex(":")


def _ip4(b: bytes) -> str:
    return ".".join(map(str, b))


def _ip6(b: bytes) -> str:
    return str(ipaddress.IPv6Address(b))


def decode(link: int, d: bytes) -> Pkt:
    p = Pkt()
    try:
        _link(link, d, p, 0)
    except (struct.error, IndexError, ValueError):
        p.info = (p.info + " (cut short)").strip()
    return p


def _link(link: int, d: bytes, p: Pkt, depth: int) -> None:
    if link == 1:
        p.src, p.dst, p.smac = _mac(d[6:12]), _mac(d[0:6]), _mac(d[6:12])
        et, off = struct.unpack_from(">H", d, 12)[0], 14
        while et in (0x8100, 0x88A8, 0x9100):
            tci, et = struct.unpack_from(">HH", d, off)
            p.vlan.append(tci & 0xFFF)
            off += 4
        if et < 0x600:
            stp = d[off:off + 2] == b"\x42\x42"
            cdp = d[off:off + 8] == b"\xaa\xaa\x03\x00\x00\x0c\x20\x00"
            p.proto = "STP" if stp else "CDP" if cdp else "LLC"
            return
        _ether(et, d[off:], p, depth)
    elif link in (12, 14, 101, 228, 229):
        _ether(0x86DD if d[0] >> 4 == 6 else 0x0800, d, p, depth)
    elif link == 113:
        _ether(struct.unpack_from(">H", d, 14)[0], d[16:], p, depth)
    elif link == 276:
        _ether(struct.unpack_from(">H", d, 0)[0], d[20:], p, depth)
    elif link in (0, 108):
        _ether(0x86DD if d[4] >> 4 == 6 else 0x0800, d[4:], p, depth)
    else:
        p.proto = f"link type {link}"


def _ether(et: int, d: bytes, p: Pkt, depth: int) -> None:
    if et == 0x0800:
        ihl, total = (d[0] & 0xF) * 4, struct.unpack_from(">H", d, 2)[0]
        if ihl < 20:
            raise ValueError("bad IPv4 header")
        p.src, p.dst, p.ipid = _ip4(d[12:16]), _ip4(d[16:20]), struct.unpack_from(">H", d, 4)[0]
        frag = struct.unpack_from(">H", d, 6)[0]
        if frag & 0x1FFF:
            p.proto, p.info = "IP fragment", f"offset {(frag & 0x1FFF) * 8}"
            return
        # a capture taken before segmentation offload has total length 0
        _l4(d[9], d[ihl:], (total or len(d)) - ihl, p, depth)
    elif et == 0x86DD:
        plen, nxt = struct.unpack_from(">HB", d, 4)
        p.src, p.dst, off = _ip6(d[8:24]), _ip6(d[24:40]), 40
        while nxt in (0, 43, 60):  # hop-by-hop, routing, destination options
            nxt, ext = d[off], (d[off + 1] + 1) * 8
            off, plen = off + ext, plen - ext
        if nxt == 44:
            p.proto = "IP fragment"
            return
        _l4(nxt, d[off:], plen, p, depth)
    elif et == 0x0806:
        op = struct.unpack_from(">H", d, 6)[0]
        smac, sip, tip = _mac(d[8:14]), _ip4(d[14:18]), _ip4(d[24:28])
        if len(d) < 28:
            raise ValueError("short ARP")
        p.proto, p.arp, p.src, p.dst = "ARP", (op, sip, smac, tip), sip, tip
        p.info = f"who has {tip}? tell {sip} ({smac})" if op == 1 else f"{sip} is at {smac}"
    else:
        p.proto = ETH.get(et, f"ethertype 0x{et:04x}")


def _inner(link: int, d: bytes, p: Pkt, depth: int, label: str) -> None:
    """Replace the outer headers by the tunnelled packet, remembering the tunnel."""
    q = Pkt()
    q.tunnel = (p.tunnel + " > " if p.tunnel else "") + f"{label} {p.src}>{p.dst}"
    if depth < 3:
        try:
            _link(link, d, q, depth + 1)
        except (struct.error, IndexError, ValueError):
            q.info = (q.info + " (cut short)").strip()
    p.__dict__.update(q.__dict__)


def _l4(proto: int, d: bytes, size: int, p: Pkt, depth: int) -> None:
    if proto == 6:
        p.proto = "TCP"
        p.sport, p.dport, p.seq, p.ack, off, p.flags, p.win = struct.unpack_from(">HHIIBBH", d)
        hlen = (off >> 4) * 4
        p.paylen = max(0, size - hlen)
        names = "+".join(n for bit, n in TCP_FLAGS if p.flags & bit)
        if p.flags & 0x02:
            p.mss = _mss(d[20:hlen])
        p.info = f"{names} seq={p.seq} ack={p.ack} win={p.win} len={p.paylen}" + (f" mss={p.mss}" if p.mss else "")
    elif proto == 17:
        p.proto = "UDP"
        p.sport, p.dport, ln = struct.unpack_from(">HHH", d)
        p.paylen = max(0, ln - 8)
        p.info = f"len={p.paylen}"
        if p.dport in VXLAN_PORTS and len(d) >= 16:
            _inner(1, d[16:], p, depth, f"VXLAN vni {int.from_bytes(d[12:15], 'big')}")
        elif 53 in (p.sport, p.dport):
            _dns(d[8:], p)
    elif proto in (1, 58):
        p.proto = "ICMP" if proto == 1 else "ICMPv6"
        t, c = d[0], d[1]
        p.icmp = (t, c)
        if t in ((8, 0) if proto == 1 else (128, 129)):
            p.icmp_id = struct.unpack_from(">HH", d, 4)
            p.info = ("echo request" if t in (8, 128) else "echo reply") + f" id={p.icmp_id[0]} seq={p.icmp_id[1]}"
        elif proto == 1 and t == 3:
            p.info = UNREACH.get(c, f"unreachable code {c}")
            if c == 4:
                p.info += f", next-hop MTU {struct.unpack_from('>H', d, 6)[0]}"
            if len(d) >= 28:
                p.info += f" (for a packet {_ip4(d[20:24])} > {_ip4(d[24:28])})"
        elif proto == 1 and t == 11:
            p.info = "TTL expired in transit"
        elif proto == 58 and t == 2:
            p.info = f"packet too big, MTU {struct.unpack_from('>I', d, 4)[0]}"
        elif proto == 58 and t in (135, 136):
            p.info = "neighbour solicitation" if t == 135 else "neighbour advertisement"
        else:
            p.info = f"type {t} code {c}"
    elif proto == 47:
        flags, inner = struct.unpack_from(">HH", d)
        off = 4 + (4 if flags & 0x8000 else 0) + (4 if flags & 0x2000 else 0) + (4 if flags & 0x1000 else 0)
        if inner == 0x88BE:  # ERSPAN type II has a sequence number and its own header, type I neither
            _inner(1, d[off + (8 if flags & 0x1000 else 0):], p, depth, "ERSPAN")
        elif inner == 0x22EB:
            _inner(1, d[off + 12 + (8 if d[off + 11] & 1 else 0):], p, depth, "ERSPAN")
        elif inner in (0x0800, 0x86DD):
            _inner(101, d[off:], p, depth, "GRE")
        else:
            p.proto = "GRE"
    else:
        p.proto = IP_NAMES.get(proto, f"IP protocol {proto}")


def _mss(opts: bytes) -> int:
    i = 0
    while i < len(opts):
        if opts[i] == 0:
            break
        if opts[i] == 1:
            i += 1
            continue
        if i + 1 >= len(opts) or opts[i + 1] < 2:
            break
        if opts[i] == 2 and i + 4 <= len(opts):
            return struct.unpack_from(">H", opts, i + 2)[0]
        i += opts[i + 1]
    return 0


def _dns(d: bytes, p: Pkt) -> None:
    if len(d) < 17:
        return
    ident, flags, qd = struct.unpack_from(">HHH", d)
    if qd != 1:
        return
    labels, off = [], 12
    while off < len(d) and d[off] and d[off] < 64 and len(labels) < 40:
        labels.append(d[off + 1:off + 1 + d[off]].decode("ascii", "replace"))
        off += 1 + d[off]
    name = "".join(ch if ch.isprintable() else "?" for ch in ".".join(labels))[:200]
    answer, rcode = bool(flags & 0x8000), flags & 0xF
    p.dns = (ident, answer, rcode, name)
    p.info = f"DNS {'answer' if answer else 'query'} {name}"
    if answer and rcode:
        p.info += f" {RCODE.get(rcode, rcode)}"


# -------------------------------------------------------------- analysing --- #
@dataclass
class Side:
    packets: int = 0
    bytes: int = 0
    next_seq: int | None = None
    last_new: float = 0.0  # when next_seq last moved
    retrans: int = 0
    reorder: int = 0
    zero_win: int = 0
    rst: int = 0
    fin: int = 0
    syn: int = 0
    synack: int = 0
    mss: int = 0
    last_id: tuple = ()
    last_at: float = 0.0


@dataclass
class Flow:
    a: str  # who started it (or was seen first)
    b: str
    proto: str
    first: float
    last: float
    tunnel: str = ""
    sides: dict[str, Side] = field(default_factory=dict)
    syn_at: float | None = None
    rtt: float | None = None

    def side(self, who: str) -> Side:
        return self.sides.setdefault(who, Side())


def _end(ip: str, port: int) -> str:
    return (f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}") if port else ip


def _ms(s: float) -> str:
    return f"{s * 1000:.1f} ms" if s < 1 else f"{s:.2f} s"


def _seq_after(a: int, b: int) -> int:
    """a - b in sequence space (wraps at 2^32)."""
    return (a - b + 0x80000000 & 0xFFFFFFFF) - 0x80000000


def _tcp(f: Flow, p: Pkt, t: float, src: str) -> bool:
    """Update the flow; False when this is a second copy of the packet just seen."""
    s = f.side(src)
    ident = (p.ipid, p.seq, p.ack, p.flags, p.paylen)
    if p.ipid and s.last_id == ident and 0 <= t - s.last_at <= COPY_S:
        return False
    s.last_id, s.last_at = ident, t
    syn, ack = p.flags & 0x02, p.flags & 0x10
    if syn:
        s.mss = p.mss or s.mss
        if ack:
            s.synack += 1
            if f.syn_at is not None and f.rtt is None:
                f.rtt = t - f.syn_at
        else:
            s.syn += 1
            if f.syn_at is None:
                f.syn_at = t
    s.rst += bool(p.flags & 0x04)
    s.fin += bool(p.flags & 0x01)
    s.zero_win += p.win == 0 and not p.flags & 0x06
    size = p.paylen + bool(syn) + bool(p.flags & 0x01)
    if size and not p.flags & 0x04:
        new_next = p.seq + size & 0xFFFFFFFF
        if s.next_seq is None or _seq_after(new_next, s.next_seq) > 0:
            s.next_seq, s.last_new = new_next, t
        elif p.paylen <= 1 and _seq_after(p.seq, s.next_seq) == -1:
            pass  # keep-alive
        elif not syn:
            if t - s.last_new < REORDER_S:
                s.reorder += 1
            else:
                s.retrans += 1
    return True


def analyse(data: bytes, tz: str = "UTC") -> tuple[str, str, str]:
    """(overview, full text, warning)."""
    zone = ZoneInfo(tz)
    n = copies = total_bytes = snapped = 0
    first = last = 0.0
    protos: Counter = Counter()
    vlans: Counter = Counter()
    tunnels: Counter = Counter()
    talkers: Counter = Counter()
    flows: dict[tuple, Flow] = {}
    icmp: Counter = Counter()
    arp_asked: Counter = Counter()
    arp_macs: dict[str, set[str]] = {}
    pings: dict[tuple, bool] = {}
    dns_open: dict[tuple, str] = {}
    dns_bad: Counter = Counter()
    listed: list[str] = []
    more = False
    for t, link, orig, raw in packets(data):
        if n >= MAX_PACKETS:
            more = True
            break
        n += 1
        if n == 1:
            first = last = t
        first, last = min(first, t), max(last, t)
        total_bytes += orig
        snapped += orig > len(raw)
        p = decode(link, raw)
        protos[p.proto] += 1
        for v in p.vlan:
            vlans[v] += 1
        if p.tunnel:
            tunnels[p.tunnel] += 1
        src, dst = _end(p.src, p.sport), _end(p.dst, p.dport)
        note = ""
        if p.proto in ("TCP", "UDP"):
            talkers[p.src] += orig
            key = (p.proto, *sorted((src, dst)))
            f = flows.get(key)
            if f is None:
                server_first = p.flags & 0x12 == 0x12  # the capture started on a SYN+ACK
                f = flows[key] = Flow(*((dst, src) if server_first else (src, dst)), p.proto, t, t, p.tunnel)
            if p.proto == "TCP" and not _tcp(f, p, t, src):
                copies += 1
                note = " [second copy]"
            else:
                s = f.side(src)
                s.packets, s.bytes = s.packets + 1, s.bytes + p.paylen
            f.last = max(f.last, t)
        if p.icmp and not p.info.startswith(("echo", "neighbour", "type")):
            icmp[f"{p.src} to {p.dst}: {p.info}"] += 1
        elif p.icmp and "echo" in p.info:
            asked = "request" in p.info
            pair = (p.src, p.dst) if asked else (p.dst, p.src)
            k = (*pair, *p.icmp_id)
            pings[k] = pings.get(k, False) or not asked
        if p.arp:
            op, sip, smac, tip = p.arp
            if op == 1 and sip != tip:
                arp_asked[tip] += 1
            if sip != "0.0.0.0":
                arp_macs.setdefault(sip, set()).add(smac)
        if p.dns:
            ident, answer, rcode, name = p.dns
            if answer:
                dns_open.pop((dst, src, ident), None)
                if rcode:
                    dns_bad[f"{name}: {RCODE.get(rcode, f'error {rcode}')} from {p.src}"] += 1
            else:
                dns_open[(src, dst, ident)] = name
        if n <= MAX_LISTED:
            listed.append(f"#{n} +{t - first:.6f} {src} > {dst} {p.proto} {p.info}{note}"
                          + (f" vlan={','.join(map(str, p.vlan))}" if p.vlan else "")
                          + (f" [{p.tunnel}]" if p.tunnel else ""))
    if not n:
        raise ValueError("the capture holds no packets")

    probs = _problems(flows, icmp, arp_asked, arp_macs, pings, dns_open, dns_bad)
    span = last - first
    when = (f"{datetime.fromtimestamp(first, zone):%d/%m/%Y %H:%M:%S} to {datetime.fromtimestamp(last, zone):%H:%M:%S}"
            f" {tz}" if first else "no times in the file")
    head = [f"Packet capture: {n:,}{'+' if more else ''} packets, {total_bytes / 1e6:.2f} MB on the wire, "
            f"{_ms(span)}, {when}",
            "Protocols: " + ", ".join(f"{k} {v:,}" for k, v in protos.most_common(12))]
    if vlans:
        head.append("VLANs: " + ", ".join(f"{v} ({c:,})" for v, c in vlans.most_common(12)))
    if tunnels:
        head.append("Opened tunnels (what follows is the inner traffic): "
                    + "; ".join(f"{k} ({c:,})" for k, c in tunnels.most_common(5)))
    if copies:
        head.append(f"{copies:,} TCP packets were captured twice (typical of SPAN in both directions) and are "
                    "counted once below.")
    order = sorted(flows.values(), key=lambda f: -sum(s.bytes for s in f.sides.values()))
    head.append(f"{len(flows):,} TCP/UDP conversations. Most traffic from: "
                + (", ".join(f"{ip} ({b / 1e6:.2f} MB)" for ip, b in talkers.most_common(5)) or "none"))
    what = ["What looks wrong:"] + ([f"- {x}" for x in probs] or ["- nothing stood out in the headers"])
    what.append("(TCP: a missing half of a conversation can also mean the capture point saw one direction only.)")
    table = ["Conversations, biggest first (client <> server):"] + [_flow_line(f, first) for f in order[:MAX_FLOWS]]
    if len(order) > MAX_FLOWS:
        table.append(f"(+{len(order) - MAX_FLOWS:,} smaller ones)")
    body = ["Packets (number, seconds from the start, who > whom):"] + listed
    warning = ""
    if more:
        warning = f"Only the first {MAX_PACKETS:,} packets were read."
    elif n > MAX_LISTED:
        warning = f"All {n:,} packets were analysed; the first {MAX_LISTED:,} are listed one by one."
    if snapped:
        head.append(f"{snapped:,} packets were captured without their full payload (snap length); headers are intact.")
    overview = "\n".join(head + what + table[:9])
    return overview, "\n".join([*head, "", *what, "", *table, "", *body]), warning


def _flow_line(f: Flow, first: float) -> str:
    a, b = f.side(f.a), f.side(f.b)
    out = (f"{f.proto} {f.a} <> {f.b}: {a.packets:,}/{b.packets:,} packets, {a.bytes:,}/{b.bytes:,} payload bytes, "
           f"+{f.first - first:.3f}s for {_ms(f.last - f.first)}")
    if f.proto == "TCP":
        bits = [f"handshake {_ms(f.rtt)}" if f.rtt is not None else "",
                f"mss {a.mss or '?'}/{b.mss or '?'}" if a.mss or b.mss else "",
                f"retransmits {a.retrans}/{b.retrans}" if a.retrans + b.retrans else "",
                f"out of order {a.reorder}/{b.reorder}" if a.reorder + b.reorder else "",
                f"zero window {a.zero_win}/{b.zero_win}" if a.zero_win + b.zero_win else "",
                f"RST {a.rst}/{b.rst}" if a.rst + b.rst else ""]
        out += "".join(f", {x}" for x in bits if x)
    return out


def _problems(flows, icmp, arp_asked, arp_macs, pings, dns_open, dns_bad) -> list[str]:
    def rows(kind: str, items: list[str]) -> list[str]:
        if len(items) > MAX_ROWS:
            items = [*items[:MAX_ROWS], f"{kind}: {len(items) - MAX_ROWS} more like these"]
        return items

    tcp = [f for f in flows.values() if f.proto == "TCP"]
    silent, refused, resets, slow, zero = [], [], [], [], []
    for f in tcp:
        a, b = f.side(f.a), f.side(f.b)
        if a.syn and not b.packets:
            silent.append(f"No answer: {f.a} sent {a.syn} SYN to {f.b}, nothing came back")
        elif a.syn and not b.synack and b.rst:
            refused.append(f"Refused: {f.b} answered the SYN from {f.a} with RST")
        elif a.rst + b.rst:
            who = [x for x, s in ((f.a, a), (f.b, b)) if s.rst]
            resets.append(f"Reset: {f.a} <> {f.b} was reset by {' and '.join(who)} after "
                          f"{a.bytes + b.bytes:,} payload bytes")
        for who, s in ((f.a, a), (f.b, b)):
            if s.retrans and (s.retrans >= 3 or s.retrans * 50 >= s.packets):
                slow.append((s.retrans, f"Retransmissions: {who} resent {s.retrans} of {s.packets:,} packets to "
                             f"{f.b if who == f.a else f.a}"))
            if s.zero_win:
                zero.append(f"Zero window: {who} told {f.b if who == f.a else f.a} to stop sending {s.zero_win} times "
                            "(the receiver is not keeping up)")
    slow = [x for _, x in sorted(slow, key=lambda x: -x[0])]
    out = rows("no answer", silent) + rows("refused", refused) + rows("reset", resets)
    out += rows("retransmissions", slow) + rows("zero window", zero)
    out += rows("ICMP", [f"ICMP from {k}" + (f" ({c} times)" if c > 1 else "") for k, c in icmp.most_common()])
    lost: Counter = Counter()
    sent: Counter = Counter()
    for (src, dst, *_), answered in pings.items():
        sent[(src, dst)] += 1
        lost[(src, dst)] += not answered
    out += rows("ping", [f"Ping: {c} of {sent[k]} echo requests from {k[0]} to {k[1]} got no reply"
                         for k, c in lost.most_common() if c])
    out += rows("ARP", [f"ARP: nobody answered for {ip} ({c} requests)" for ip, c in arp_asked.most_common()
                        if c >= 2 and ip not in arp_macs])
    out += rows("duplicate IP", [f"Duplicate IP: {ip} was announced by {len(m)} MAC addresses ({', '.join(sorted(m))})"
                                 for ip, m in arp_macs.items() if len(m) > 1])
    out += rows("DNS", [f"DNS: {k}" + (f" ({c} times)" if c > 1 else "") for k, c in dns_bad.most_common()])
    quiet = Counter((name, dst) for (_, dst, _), name in dns_open.items())
    out += rows("DNS", [f"DNS: no answer from {dst} for {name}" + (f" ({c} queries)" if c > 1 else "")
                        for (name, dst), c in quiet.most_common()])
    return out
