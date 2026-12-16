"""Sanitized reports for vendor support (TAC): the same report, with every real name, address and secret swapped
for a placeholder, so it can be handed to Cisco, VMware/Broadcom or any vendor's support after a human review.

How a report is made safe:

* Secrets are blanked to `<redacted>` (the same rules as indexing, app/ingestion/redact.py). Never kept anywhere.
* Names and addresses get a consistent placeholder: the same real name is the same placeholder everywhere in the
  report (ORION -> TENANT-1 in a DN, in prose and in a table), so the report stays readable and TAC can still follow
  "EPG-2 in TENANT-1 lost its path to BD-3".
  - IPv4 keeps its shape: every real /24 maps to its own /24 in 198.18.0.0/15 (RFC 2544, never routed) and the host
    part stays, so "same subnet" and "different subnet" stay true. IPv6 does the same with 2001:db8::/32 per /64.
  - MACs become locally administered 02:00:00:xx:xx:xx; host names host-N.example.net; e-mails userN@example.net.
  - ACI objects in DNs and in text (tenant, AP, EPG, BD, VRF, L3Out, contract, ...), Avi objects (virtual service,
    pool, SE group, cloud, ...), user names, serial numbers, site names, and every name from the site glossary,
    the private denylist, the Sites page and the team's own list.
  - What TAC needs stays: product names, versions, fault codes, node IDs, interface names, built-in names (common,
    infra, mgmt, default), vendor domains, and anything the team marks "keep".
* After sanitizing, a leak check runs on the result: the leakcheck denylist and secret rules (app.leakcheck), every
  real value that was replaced, and the detectors again. A report with a hit can't be approved or exported.

The mapping (real -> placeholder) stays on-prem with the report, so TAC's reply can be translated back
(`reveal`). Everything here is offline and deterministic; the rules are config (sanitize.yaml), not code.

    # sanitize.yaml (MAMBA_TAC_SANITIZE_FILE, or sanitize.yaml at the top of the import folder)
    mask:                 # all on by default
      ip: true
      mac: true
      email: true
      hostnames: true     # FQDNs, URL hosts, \\\\server\\share
      users: true
      serials: true
      aci: true           # tenant/AP/EPG/BD/VRF/L3Out/contract... names
      avi: true           # virtual service/pool/SE group/cloud... names
      sites: true         # names on the Sites page / .env
    ip_mode: subnet       # subnet (198.18.x.y, keeps subnets) | token (IP-1, IP-2)
    internal_domains: [corp.local, bank.co.il]   # any name ending in these is masked, even without a TLD match
    keep_domains: [cisco.com, vmware.com]        # added to the built-in vendor list
    keep_ips: [8.8.8.8/32]                       # added to the built-in list (loopback, netmasks, docs ranges)
    keep: [PROD, web]                            # words never masked (case-insensitive)
    terms:                                       # always masked
      - {text: "Acme Bank", kind: customer}
      - {regex: "\\\\bDC[0-9]-[A-Z0-9-]+\\\\b", kind: host}
"""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.ingestion import redact as _redact

log = logging.getLogger("mamba.sanitize")
SECRET = _redact.R  # "<redacted>"

# kind -> placeholder prefix. Kinds not listed use NAME.
PREFIX = {
    "tenant": "TENANT", "ap": "AP", "epg": "EPG", "bd": "BD", "vrf": "VRF", "l3out": "L3OUT", "extepg": "EXTEPG",
    "contract": "CONTRACT", "filter": "FILTER", "esg": "ESG", "l4l7": "L4L7", "vs": "VS", "pool": "POOL",
    "poolgroup": "POOLGROUP", "segroup": "SEGROUP", "cloud": "CLOUD", "gslb": "GSLB", "vsvip": "VSVIP",
    "host": "HOST", "site": "SITE", "user": "USER", "serial": "SERIAL", "customer": "CUSTOMER",
    "application": "APP", "network": "NET", "environment": "ENV", "domain": "DOMAIN", "ip": "IP", "ipv6": "IPV6",
}
KINDS = sorted({*PREFIX, "fqdn", "email", "mac", "name", "secret"})
MASKS = ("ip", "mac", "email", "hostnames", "users", "serials", "aci", "avi", "sites")

# Never masked: what TAC needs and what identifies nobody.
KEEP_WORDS = {
    "common", "infra", "mgmt", "default", "uni", "overlay-1", "inb", "oob", "black-hole", "copp-default",
    "admin", "root", "system", "none", "null", "true", "false", "n/a", "unknown", "any", "all", "global",
    "admin-tenant", "avi", "apic", "ndo", "vcenter", "esxi", "nsx", "aci", "epg", "bd", "vrf", "tenant",
    "pool", "cloud", "default-group", "default-cloud", "system-default", "is", "was", "are", "has", "had", "the",
    "a", "an", "and", "or", "of", "in", "on", "to", "for", "with", "from", "by", "it", "its", "this", "that",
    "these", "those", "which", "where", "when", "not", "no", "yes", "up", "down", "name", "names", "object",
}
KEEP_DOMAINS = {
    "cisco.com", "vmware.com", "broadcom.com", "avinetworks.com", "microsoft.com", "redhat.com", "openshift.com",
    "ietf.org", "rfc-editor.org", "kubernetes.io", "github.com", "paloaltonetworks.com", "example.com",
    "example.net", "example.org", "localhost", "grafana.com", "nvidia.com",
}
KEEP_NETS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/32", "127.0.0.0/8", "255.0.0.0/8", "224.0.0.0/24", "169.254.0.0/16", "198.18.0.0/15",
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "::/128", "::1/128", "2001:db8::/32", "ff02::/16",
    "fe80::/10")]
# Two-label names that are files, not hosts.
FILE_EXT = {
    "py", "md", "txt", "log", "json", "yaml", "yml", "conf", "cfg", "ini", "html", "htm", "pdf", "zip", "bin",
    "iso", "ova", "ovf", "tar", "gz", "tgz", "exe", "sh", "xml", "csv", "xlsx", "docx", "pptx", "png", "jpg",
    "js", "ts", "tsx", "pem", "crt", "key", "img", "rpm", "deb", "pkg", "sql", "db", "bak", "tmp", "out", "rs",
    "go", "java", "c", "h", "pl", "ps1", "bat", "dll", "so", "msi", "dmg", "vsdx", "pcap", "pcapng", "dn",
    "name", "id", "status", "state", "attributes", "children", "imdata", "x", "s", "e", "g", "i",
}
TLDS = {
    "com", "net", "org", "local", "lan", "corp", "internal", "intra", "intranet", "home", "io", "co", "gov", "mil",
    "edu", "int", "info", "biz", "arpa", "cloud", "dev", "app", "site", "online", "tech", "mgmt", "prod", "test",
    "domain", "ad", "priv", "private", "dc", "infra", "bank", "global",
}

# ---------------------------------------------------------------- detectors ---- #
_OCT = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
RX_IPV4 = re.compile(rf"(?<![\w.]){_OCT}(?:\.{_OCT}){{3}}(?:/(?:3[0-2]|[12]?\d))?(?![\w]|\.\d)")
RX_IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:/\d{1,3})?(?![\w:])")
RX_MAC = re.compile(r"(?<![\w:.-])(?:[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
                    r"|[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4})(?![\w:.-])")
RX_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![\w-])")
RX_FQDN = re.compile(r"(?<![\w@.-])((?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+([A-Za-z]{2,24}))"
                     r"(?![\w-]|\.\w)")
RX_URL_HOST = re.compile(r"(?i)\b(?:https?|ldaps?|smb|ssh|ftp)://(?:[^@/\s]+@)?([^/\s:'\"\]>)`,]+)")
RX_UNC = re.compile(r"(?<!\\)\\\\([A-Za-z0-9][A-Za-z0-9.-]*)\\")
RX_DOMAIN_USER = re.compile(r"(?<![\w\\])([A-Z][A-Z0-9-]{1,14})\\([A-Za-z][\w.$-]{1,40})(?![\w\\])")
RX_SERIAL_CISCO = re.compile(r"(?<![\w-])(?:FDO|FOC|SAL|SAD|FGE|JAF|SSI|FLM|JPG|FCH|FCW|FTX|JMX|WZP|FHH|FDT|TME)"
                             r"[0-9A-Z]{8}(?![\w-])")
RX_SERIAL_KEY = re.compile(r"(?i)\b(?:serial(?:[ _-]?(?:number|no))?|s/n|sn)\b[\"']?\s*[:=#]?\s*[\"']?"
                           r"([A-Z0-9][A-Z0-9-]{5,24})")
RX_USER_KEY = re.compile(r"(?i)(?<![\w-])(?:user(?:name)?|login|operator|owner|created[_ ]by|modified[_ ]by|"
                         r"submitted[_ ]by|resolved[_ ]by|changed[_ ]by|requested[_ ]by|uid|cn)"
                         r"[\"']?\s*[:=]\s*[\"']?([A-Za-z][\w.$\\-]{1,64})")

# ACI DN segments: prefix -> kind
DN_KIND = {"tn": "tenant", "ap": "ap", "epg": "epg", "BD": "bd", "ctx": "vrf", "out": "l3out", "instP": "extepg",
           "brc": "contract", "flt": "filter", "esg": "esg", "lDevVip": "l4l7", "cep": "",
           "subj": "", "graphcont": "", "AbsGraph": "l4l7"}
RX_DN = re.compile(r"(?:(?<=/)(tn|ap|epg|BD|ctx|out|instP|brc|flt|esg|lDevVip|AbsGraph)|(?<![\w-])(tn))-"
                   r"([^/\]\s\"',;)`|<>]+)")
# Avi object refs: https://ctrl/api/<type>/<uuid>#<name>
AVI_REF_KIND = {"virtualservice": "vs", "pool": "pool", "poolgroup": "poolgroup", "serviceenginegroup": "segroup",
                "cloud": "cloud", "tenant": "tenant", "vrfcontext": "vrf", "vsvip": "vsvip",
                "gslbservice": "gslb", "serviceengine": "host"}
RX_AVI_REF = re.compile(r"/api/(\w+)/[\w-]+#([^\"'\s,;)\]}]+)")
# names after a label word, in text, tables and JSON/YAML
LABELS: list[tuple[str, str, str]] = [  # (regex of the label, kind, mask group)
    (r"tenants?", "tenant", "aci"), (r"(?:application|app)[ _-]?profiles?|\bAPs?", "ap", "aci"),
    (r"epgs?|end[ -]?point[ -]?groups?", "epg", "aci"), (r"bridge[ _-]?domains?|bds?", "bd", "aci"),
    (r"vrfs?|ctx|contexts?|private[ _-]?networks?", "vrf", "aci"), (r"l3[ _-]?outs?", "l3out", "aci"),
    (r"external[ _-]?epgs?|ext[ _-]?epgs?|instp", "extepg", "aci"), (r"contracts?", "contract", "aci"),
    (r"filters?", "filter", "aci"), (r"esgs?", "esg", "aci"),
    (r"virtual[ _-]?services?|virtualservices?|vs[ _-]?name|vs(?=[\"']?\s*[:=])", "vs", "avi"),
    (r"pool[ _-]?groups?", "poolgroup", "avi"), (r"pools?(?:[ _-]?name)?", "pool", "avi"),
    (r"(?:service[ _-]?engine|se)[ _-]?groups?", "segroup", "avi"), (r"clouds?", "cloud", "avi"),
    (r"gslb[ _-]?services?", "gslb", "avi"), (r"vs[ _-]?vips?", "vsvip", "avi"),
    (r"host[ _-]?names?|hosts?|devices?|switch(?:es)?|leaf[ _-]?names?|spine[ _-]?names?|node[ _-]?names?|"
     r"servers?|controllers?|vcenters?|apics?", "host", "hostnames"),
    (r"sites?|fabrics?|data[ _-]?centers?|dcs?", "site", "sites"),
]
_LABEL_RX = [(re.compile(rf"(?i)(?<![\w-])(?:{lab})[\"'`]?(?:\s*[:=]\s*|\s+)([\"'`]?)"
                         r"([^\s\"'`,;:()\[\]{}<>|/]{2,80})\1(?!/)", re.U), kind, grp) for lab, kind, grp in LABELS]
# a name found after a label is taken only if it looks like an identifier, not an English word ("Payments" is
# not taken from prose; the glossary, a DN or the team's list catches it)
_IDENT = re.compile(r"[0-9_.\-]|[^\x00-\x7f]|[A-Z].*[A-Z]")
_NOT_A_NAME = re.compile(r"^(?:\d+|[\d.]+|\d+(?:ms|s|m|h|d|%)|[a-z]+)$")
_DN_PREFIX = re.compile(r"(?:tn|ap|epg|BD|ctx|out|instP|brc|flt|esg|lDevVip|uni)[-/]")  # a DN: read as a DN
_PORTISH = re.compile(r"(?:node|pod|leaf|spine)-?\d+|\d+/\d+(?:/\d+)?|eth\S+", re.I)
_VERSION_CTX = re.compile(r"(?i)(?:version|ver|release|firmware|build|code|v|image|train)[\s:=(\"']*$")


def word_rx(name: str) -> re.Pattern[str]:
    """A name as a whole word, also inside compound names: ORION in phys-ORION, ORION_BD and ORION.prod
    (letters and digits around it make it another word; '-', '_', '.' and '/' don't)."""
    return re.compile(rf"(?<![^\W_]){re.escape(name)}(?![^\W_])", re.I)


# ---------------------------------------------------------------- rules ---- #
@dataclass
class Term:
    kind: str
    text: str = ""
    regex: str = ""
    source: str = "page"  # page | file | glossary | denylist | sites
    same_as: str = ""  # an alias: share this name's placeholder (glossary aliases)

    def pattern(self) -> re.Pattern[str] | None:
        try:
            if self.regex:
                return re.compile(self.regex, re.I)
            if len(self.text.strip()) >= 2:
                return word_rx(self.text.strip())
        except re.error:
            return None
        return None


@dataclass
class Rules:
    mask: dict[str, bool] = field(default_factory=lambda: dict.fromkeys(MASKS, True))
    ip_mode: str = "subnet"
    internal_domains: list[str] = field(default_factory=list)
    keep_domains: set[str] = field(default_factory=lambda: set(KEEP_DOMAINS))
    keep_nets: list[Any] = field(default_factory=lambda: list(KEEP_NETS))
    keep: set[str] = field(default_factory=lambda: set(KEEP_WORDS))
    terms: list[Term] = field(default_factory=list)
    file: str = ""
    error: str = ""
    sources: dict[str, int] = field(default_factory=dict)  # where the terms came from: counts only
    tokens: set[str] = field(default_factory=set)  # this report's placeholders (never masked again)

    def on(self, group: str) -> bool:
        return self.mask.get(group, True)

    def kept(self, value: str) -> bool:
        v = value.strip().strip("\"'`").lower()
        return v in self.keep or v in self.tokens or v == SECRET

    def domain_kept(self, host: str) -> bool:
        h = host.lower().rstrip(".")
        return any(h == d or h.endswith("." + d) for d in self.keep_domains)

    def internal(self, host: str) -> bool:
        h = host.lower().rstrip(".")
        return any(h == d or h.endswith("." + d) for d in self.internal_domains)

    def ip_kept(self, ip: Any) -> bool:
        return any(ip.version == n.version and ip in n for n in self.keep_nets)


def sanitize_file() -> Path | None:
    from app.config import get_settings

    s = get_settings()
    for p in (s.tac_sanitize_file, str(Path(s.import_dir) / "sanitize.yaml"), str(Path(s.import_dir) / "sanitize.yml")):
        if p and Path(p).expanduser().is_file():
            return Path(p).expanduser()
    return None


def parse_rules(data: dict[str, Any], rules: Rules | None = None) -> Rules:
    r = rules or Rules()
    for k, v in (data.get("mask") or {}).items():
        if k in MASKS:
            r.mask[k] = bool(v)
    if str(data.get("ip_mode", "")).lower() in ("subnet", "token"):
        r.ip_mode = str(data["ip_mode"]).lower()
    r.internal_domains += [str(d).lower().lstrip(".") for d in data.get("internal_domains") or [] if str(d).strip()]
    r.keep_domains |= {str(d).lower().lstrip(".") for d in data.get("keep_domains") or [] if str(d).strip()}
    for n in data.get("keep_ips") or []:
        try:
            r.keep_nets.append(ipaddress.ip_network(str(n), strict=False))
        except ValueError:
            r.error = f"keep_ips: not a network: {n}"
    r.keep |= {str(w).strip().lower() for w in data.get("keep") or [] if str(w).strip()}
    for t in data.get("terms") or []:
        if isinstance(t, str):
            t = {"text": t}
        if not isinstance(t, dict):
            continue
        term = Term(kind=str(t.get("kind") or "name").lower(), text=str(t.get("text") or t.get("match") or ""),
                    regex=str(t.get("regex") or ""), source="file")
        if term.pattern() is None:
            r.error = f"terms: unusable entry {t!r}"
            continue
        r.terms.append(term)
    return r


def load_rules(extra_terms: list[Term] | None = None, extra_keep: list[str] | None = None) -> Rules:
    """Built-in defaults + sanitize.yaml + glossary names + denylist + site names + the team's list (DB rows)."""
    r = Rules()
    f = sanitize_file()
    if f:
        r.file = str(f)
        try:
            import yaml

            r = parse_rules(yaml.safe_load(f.read_text(encoding="utf-8")) or {}, r)
        except Exception as exc:  # a broken file must not silently turn masking off: defaults stay on
            r.error = f"{f.name}: {exc}"
            log.warning("sanitize rules file unreadable, using defaults: %s", exc)
    r.sources["file"] = len(r.terms)
    # the site glossary: real names by definition (public: true terms are generic words)
    n = 0
    try:
        from app.ingestion import glossary

        for t in glossary.load().terms:
            if t.public:
                continue
            kind = {"other": "name"}.get(t.kind, t.kind)
            for v in t.variants:
                if len(v.strip()) >= 2:
                    r.terms.append(Term(kind=kind, text=v, source="glossary", same_as=t.name))
                    n += 1
    except Exception:
        pass
    r.sources["glossary"] = n
    # the private leak denylist (regexes of real names)
    n = 0
    try:
        from app.leakcheck import load_denylist

        for rx in load_denylist(glossary=False):
            r.terms.append(Term(kind="name", regex=rx.pattern, source="denylist"))
            n += 1
    except Exception as exc:
        r.error = r.error or f"denylist: {exc}"
    r.sources["denylist"] = n
    # the systems Mamba reads: site names and controller host names
    n = 0
    if r.on("sites") or r.on("hostnames"):
        from urllib.parse import urlsplit

        from app import sites

        for s in sites.all_sites():
            if r.on("sites") and s.name and s.name.lower() not in r.keep:
                r.terms.append(Term(kind="site", text=s.name, source="sites"))
                n += 1
            host = urlsplit(s.url).hostname or ""
            if r.on("hostnames") and host and not _is_ip(host) and not r.domain_kept(host):
                r.terms.append(Term(kind="host", text=host, source="sites"))
                n += 1
    r.sources["sites"] = n
    r.terms += extra_terms or []
    r.sources["page"] = len(extra_terms or [])
    r.keep |= {k.strip().lower() for k in extra_keep or [] if k.strip()}
    return r


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- mapping ---- #
@dataclass
class Mapping:
    """real -> placeholder for one report. Keyed case-insensitively, so ORION and orion share a placeholder."""

    entries: dict[str, dict[str, Any]] = field(default_factory=dict)  # key -> {kind, real, token, count}
    nets: dict[str, str] = field(default_factory=dict)  # real network -> placeholder network (subnet mode)

    @classmethod
    def load(cls, rows: list[dict[str, Any]] | None, nets: dict[str, str] | None = None) -> Mapping:
        m = cls()
        for e in rows or []:
            if e.get("real") and e.get("token"):
                m.entries[e["real"].lower()] = {**e, "count": int(e.get("count") or 0)}
        m.nets = dict(nets or {})
        return m

    def rows(self) -> list[dict[str, Any]]:
        return sorted(self.entries.values(), key=lambda e: (e["kind"], _natural(e["token"])))

    def _next(self, kind: str) -> int:
        return 1 + sum(1 for e in self.entries.values() if e.get("pkind") == kind)

    def token(self, kind: str, real: str, rules: Rules, same_as: str = "") -> str:
        key = real.lower()
        e = self.entries.get(key)
        if e is None:
            twin = self.entries.get(same_as.lower()) if same_as and same_as.lower() != key else None
            tok, pkind = (twin["token"], twin.get("pkind", "")) if twin else self._make(kind, real, rules)
            if twin is None and same_as and same_as.lower() != key:  # the alias came first: name its canonical too
                self.entries[same_as.lower()] = {"kind": kind, "real": same_as, "token": tok, "count": 0,
                                                 "pkind": pkind}
            alias = bool(same_as) and same_as.lower() != key
            e = self.entries[key] = {"kind": kind, "real": real, "token": tok, "count": 0,
                                     "pkind": "alias" if alias else pkind}
        e["count"] += 1
        return e["token"]

    def _make(self, kind: str, real: str, rules: Rules) -> tuple[str, str]:
        if kind == "ip":
            return self._ip(real, rules), "ip"
        if kind == "mac":
            n = self._next("mac")
            return f"02:00:00:{(n >> 16) & 255:02x}:{(n >> 8) & 255:02x}:{n & 255:02x}", "mac"
        if kind == "email":
            return f"user{self._next('email')}@example.net", "email"
        if kind == "fqdn":
            return f"host-{self._next('fqdn')}.example.net", "fqdn"
        p = PREFIX.get(kind, "NAME")
        return f"{p}-{self._next(p)}", p

    def _ip(self, real: str, rules: Rules) -> str:
        addr, _, plen = real.partition("/")
        ip = ipaddress.ip_address(addr)
        suffix = f"/{plen}" if plen else ""
        if rules.ip_mode == "token":
            return f"{'IP' if ip.version == 4 else 'IPV6'}-{self._next('ip-token')}{suffix}"
        if ip.version == 4:
            net = str(ipaddress.ip_network(f"{addr}/24", strict=False))
            if net not in self.nets:
                k = sum(1 for v in self.nets.values() if v.startswith("198."))
                if k >= 512:  # 198.18.0.0/15 holds 512 /24s; beyond that, plain tokens
                    return f"IP-{self._next('ip-token')}{suffix}"
                self.nets[net] = f"198.{18 + k // 256}.{k % 256}.0/24"
            base = self.nets[net].split("/")[0].rsplit(".", 1)[0]
            return f"{base}.{addr.rsplit('.', 1)[1]}{suffix}"
        net = str(ipaddress.ip_network(f"{addr}/64", strict=False))
        if net not in self.nets:
            k = sum(1 for v in self.nets.values() if v.startswith("2001:db8:"))
            self.nets[net] = f"2001:db8:{k // 65536:x}:{k % 65536:x}::/64"
        host = int(ip) & ((1 << 64) - 1)
        return str(ipaddress.ip_address(int(ipaddress.ip_network(self.nets[net]).network_address) | host)) + suffix


def _natural(s: str) -> tuple:
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s))


# ---------------------------------------------------------------- finding ---- #
@dataclass
class Span:
    start: int
    end: int
    kind: str  # placeholder kind, or "secret"
    real: str
    rule: str  # which detector found it (shown in the review)
    same_as: str = ""


def _overlaps(a: Span, taken: list[Span]) -> bool:
    return any(a.start < b.end and b.start < a.end for b in taken)


def find(text: str, rules: Rules, known: list[tuple[str, str]] | None = None) -> list[Span]:
    """Every span to replace, non-overlapping, in text order. `known` = (kind, real) names already masked
    elsewhere in the same report (its body, when sanitizing the title): masked here too."""
    secrets: list[Span] = []
    for rx, _rep in _redact._ALWAYS:
        secrets += [Span(m.start(), m.end(), "secret", "", "secret") for m in rx.finditer(text)]
    for rx, _rep in _redact._DATA:
        for m in rx.finditer(text):
            if m.end() > m.end(1) and text[m.end(1):m.end()] != SECRET:
                secrets.append(Span(m.end(1), m.end(), "secret", "", "secret"))

    c: list[Span] = []

    def add(s: int, e: int, kind: str, rule: str, real: str | None = None, same_as: str = "") -> None:
        real = text[s:e] if real is None else real
        if e > s and real.strip() and not rules.kept(real):
            c.append(Span(s, e, kind, real, rule, same_as))

    for kind, real in known or []:
        for m in word_rx(real).finditer(text):
            add(m.start(), m.end(), kind, "same report")
    for t in rules.terms:
        rx = t.pattern()
        if rx is not None:
            for m in rx.finditer(text):
                if m.end() > m.start():
                    add(m.start(), m.end(), t.kind, t.source, same_as=t.same_as)
    if rules.on("aci"):
        for m in RX_DN.finditer(text):
            kind = DN_KIND.get(m.group(1) or m.group(2)) or "name"
            name = m.group(3).rstrip(".")
            if name:
                add(m.start(3), m.start(3) + len(name), kind, "aci dn")
    if rules.on("avi"):
        for m in RX_AVI_REF.finditer(text):
            add(m.start(2), m.end(2), AVI_REF_KIND.get(m.group(1).lower(), "name"), "avi ref")
    for rx, kind, grp in _LABEL_RX:
        if not rules.on(grp):
            continue
        for m in rx.finditer(text):
            name, quoted = m.group(2), bool(m.group(1))
            name = name.rstrip(".")
            if not name or rules.kept(name) or (not quoted and (not _IDENT.search(name) or _NOT_A_NAME.match(name))):
                continue
            if RX_IPV4.fullmatch(name) or _PORTISH.fullmatch(name) or _DN_PREFIX.match(name):
                continue  # addresses are handled below; node IDs and ports are not names
            add(m.start(2), m.start(2) + len(name), kind, "label")
    if rules.on("email"):
        for m in RX_EMAIL.finditer(text):
            dom = m.group(0).rsplit("@", 1)[1]
            if not rules.domain_kept(dom):
                add(m.start(), m.end(), "email", "e-mail")
    if rules.on("users"):
        for m in RX_DOMAIN_USER.finditer(text):
            add(m.start(1), m.end(1), "domain", "domain\\user")
            add(m.start(2), m.end(2), "user", "domain\\user")
        for m in RX_USER_KEY.finditer(text):
            if not _NOT_A_NAME.match(m.group(1)) or len(m.group(1)) >= 3:
                add(m.start(1), m.end(1), "user", "user")
    if rules.on("serials"):
        for m in RX_SERIAL_CISCO.finditer(text):
            add(m.start(), m.end(), "serial", "serial")
        for m in RX_SERIAL_KEY.finditer(text):
            if re.search(r"\d", m.group(1)) and re.search(r"[A-Z]", m.group(1)):
                add(m.start(1), m.end(1), "serial", "serial")
    if rules.on("hostnames"):
        for m in RX_URL_HOST.finditer(text):
            h = m.group(1).strip("[]")
            if not _is_ip(h.split("%")[0]) and not rules.domain_kept(h):
                add(m.start(1), m.end(1), "fqdn" if "." in h else "host", "url host")
        for m in RX_UNC.finditer(text):
            if not _is_ip(m.group(1)):
                add(m.start(1), m.end(1), "fqdn" if "." in m.group(1) else "host", "unc path")
        for m in RX_FQDN.finditer(text):
            host, tld = m.group(1), m.group(2).lower()
            labels = host.split(".")
            if rules.domain_kept(host) or _is_ip(host):
                continue
            if rules.internal(host) or (tld in TLDS or len(tld) == 2) and not (len(labels) == 2 and tld in FILE_EXT):
                if re.match(r"^(?:[a-z]+[A-Z]\w*)$", labels[0]) and len(labels) == 2:
                    continue  # fvBD.name, faultInst.code: a class and its property
                add(m.start(1), m.end(1), "fqdn", "host name")
    if rules.on("mac"):
        for m in RX_MAC.finditer(text):
            add(m.start(), m.end(), "mac", "mac")
    if rules.on("ip"):
        for m in RX_IPV4.finditer(text):
            if _VERSION_CTX.search(text[max(0, m.start() - 12):m.start()]):
                continue  # "version 4.2.7.1"
            ip = ipaddress.ip_address(m.group(0).split("/")[0])
            if not rules.ip_kept(ip):
                add(m.start(), m.end(), "ip", "ipv4")
        for m in RX_IPV6.finditer(text):
            raw = m.group(0)
            try:
                ip = ipaddress.ip_address(raw.split("/")[0])
            except ValueError:
                continue
            if ip.version == 6 and raw.count(":") >= 2 and not rules.ip_kept(ip) and not RX_MAC.fullmatch(raw):
                add(m.start(), m.end(), "ip", "ipv6")

    # Every other place a found name appears is the same name: mask it there too (a tenant found in a DN
    # is also masked in prose and in a table). Addresses and secrets are matched exactly already.
    named = {s.real.lower(): s for s in c if s.kind not in ("ip", "mac", "email", "secret") and len(s.real) >= 2}
    for s in named.values():
        for m in word_rx(s.real).finditer(text):
            c.append(Span(m.start(), m.end(), s.kind, s.real, s.rule, s.same_as))

    taken = list(secrets)
    for s in sorted(c, key=lambda x: (x.start, -(x.end - x.start))):
        if not _overlaps(s, taken):
            taken.append(s)
    return sorted(taken, key=lambda x: x.start)


@dataclass
class Result:
    text: str
    mapping: Mapping
    spans: list[Span]
    secrets: int


def sanitize(text: str, rules: Rules | None = None, mapping: Mapping | None = None, recount: bool = True) -> Result:
    """Placeholders already in `mapping` are reused. `recount` restarts the per-name counts (a new pass over the
    whole report); pass False to add a further piece of the same report (its title)."""
    rules = rules or load_rules()
    mapping = mapping if mapping is not None else Mapping()
    if recount:
        for e in mapping.entries.values():
            e["count"] = 0
    known = [(e["kind"], e["real"]) for e in mapping.entries.values()
             if e["kind"] not in ("ip", "mac", "email") and len(e["real"]) >= 2]
    spans = find(text, rules, known)
    out, pos, secrets = [], 0, 0
    for s in spans:
        out.append(text[pos:s.start])
        if s.kind == "secret":
            out.append(SECRET)
            secrets += 1
        else:
            out.append(mapping.token(s.kind, s.real, rules, s.same_as))
        pos = s.end
    out.append(text[pos:])
    return Result("".join(out), mapping, spans, secrets)


# ---------------------------------------------------------------- checking ---- #
def leak_check(text: str, mapping: Mapping, rules: Rules | None = None) -> list[dict[str, Any]]:
    """What in a sanitized text still looks real. Empty = clean. Shown on-prem only (excerpts hold the text)."""
    from app import leakcheck

    rules = rules or load_rules()
    rules.tokens = {e["token"].lower() for e in mapping.entries.values()}
    hits: list[dict[str, Any]] = []
    lines = text.splitlines() or [""]

    def at(pos: int) -> int:
        return text.count("\n", 0, pos) + 1

    def hit(line: int, rule: str, excerpt: str) -> None:
        h = {"line": line, "rule": rule, "excerpt": excerpt[:160]}
        if h not in hits:
            hits.append(h)

    try:
        deny = leakcheck.load_denylist()
    except Exception:
        deny = []
    for h in leakcheck.scan_text(text, deny, "report"):
        hit(h.line, h.rule, lines[h.line - 1] if 0 < h.line <= len(lines) else "")
    for e in mapping.entries.values():
        real = e["real"]
        if len(real) < 2 or not e.get("count") or rules.kept(real):
            continue  # count 0: no longer masked (kept on purpose)
        for m in word_rx(real).finditer(text):
            hit(at(m.start()), f"real {e['kind']} still in the text", real)
    for s in find(text, rules):
        if s.kind == "secret":
            hit(at(s.start), "secret", text[s.start:s.end])
        else:
            hit(at(s.start), f"unmasked {s.kind} ({s.rule})", s.real)
    return sorted(hits, key=lambda h: h["line"])


def reveal(text: str, mapping: Mapping) -> tuple[str, int]:
    """Translate placeholders back to real names (TAC's reply, read on-prem). Returns (text, replacements)."""
    by_token = {e["token"].lower(): e["real"] for e in mapping.entries.values()}
    n = 0

    def tok(m: re.Match[str]) -> str:
        nonlocal n
        real = by_token.get(m.group(0).lower())
        if real is not None:
            n += 1
            return real
        return m.group(0)

    if by_token:
        alts = "|".join(re.escape(t) for t in sorted(by_token, key=len, reverse=True))
        text = re.sub(rf"(?<![\w.:-])(?:{alts})(?![\w:-]|\.\w)", tok, text, flags=re.I)
    # addresses TAC wrote that we never sent (another host in the same placeholder subnet)
    back = {v: k for k, v in mapping.nets.items() if v.startswith("198.")}

    def ip4(m: re.Match[str]) -> str:
        nonlocal n
        addr, slash, plen = m.group(0).partition("/")
        net = str(ipaddress.ip_network(f"{addr}/24", strict=False))
        if net in back:
            n += 1
            return back[net].split("/")[0].rsplit(".", 1)[0] + "." + addr.rsplit(".", 1)[1] + slash + plen
        return m.group(0)

    return RX_IPV4.sub(ip4, text), n
