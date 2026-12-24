"""Cisco APIC REST client: READ-ONLY.

Auth uses APIC X.509 certificate request signing, so no POST to aaaLogin is
ever needed: every request is an independently signed GET. The APIC local
user behind the certificate should hold only the `read-all` role (or a custom
read-only role) on the `all` security domain.

OpenBao secret `secret/mamba/apic` keys: username, cert_name, private_key_pem

Several APIC clusters (ACI sites) are supported. List them in MAMBA_APIC_SITES as
`NAME=https://apic-url,NAME2=https://apic2-url`. Each site reads its credentials
from `secret/mamba/apic/<NAME>` when that secret exists, otherwise from the shared
`secret/mamba/apic` (the same read-only user and certificate on every APIC).
`ApicFabric` fans every read out to all sites, tags results with the site name and
keeps going when one site is unreachable (the failure is reported, not hidden).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app.config import get_settings
from app.connectors import fixtures
from app.connectors.readonly import ReadOnlyClient

log = logging.getLogger("mamba.apic")

# Shared by every ApicClient in this process, keyed by APIC URL: one gate and one short-lived result cache
# per APIC cluster, however many chats, jobs and MCP clients ask at once.
_GATES: dict[str, asyncio.Semaphore] = {}
_CACHE: dict[tuple[str, str], tuple[float, asyncio.Future]] = {}
STATS = {"requests": 0, "cache_hits": 0}


def reset_cache() -> None:
    _CACHE.clear()
    _GATES.clear()


def _ts(value: str) -> float:
    """APIC timestamps carry the controller's UTC offset; compare them as instants."""
    from datetime import UTC, datetime

    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp()


class ApicSignatureAuth(httpx.Auth):
    """Signs each request: RSA-SHA256 over METHOD + path?query + body."""

    def __init__(self, username: str, cert_name: str, private_key_pem: str):
        self.cert_dn = f"uni/userext/user-{username}/usercert-{cert_name}"
        self._key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)

    def auth_flow(self, request: httpx.Request):
        # APIC verifies the signature over the URL-*decoded* path and query, so a
        # filter such as eq(x,"y") (%22 on the wire) must be signed as '"', not '%22'.
        decoded = unquote(request.url.raw_path.decode("ascii")).encode()
        payload = request.method.encode() + decoded + (request.content or b"")
        sig = self._key.sign(payload, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr]
        request.headers["Cookie"] = (
            f"APIC-Request-Signature={base64.b64encode(sig).decode()}; "
            f"APIC-Certificate-Algorithm=v1.0; "
            f"APIC-Certificate-Fingerprint=fingerprint; "
            f"APIC-Certificate-DN={self.cert_dn}"
        )
        yield request


@dataclass
class AciFault:
    code: str
    severity: str
    dn: str
    descr: str
    created: str
    cause: str = ""
    site: str = ""


@dataclass
class Contract:
    name: str
    dn: str
    tenant: str
    filters: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    consumers: list[str] = field(default_factory=list)
    site: str = ""


def _attrs(items: list[dict], cls: str) -> list[dict]:
    return [i[cls]["attributes"] for i in items if cls in i]


def _tenant_of(dn: str) -> str:
    for part in dn.split("/"):
        if part.startswith("tn-"):
            return part[3:]
    return ""


def _epg_of(dn: str) -> str:
    # uni/tn-X/ap-Y/epg-Z/rsprov-C -> uni/tn-X/ap-Y/epg-Z
    return dn.split("/rsprov-")[0].split("/rscons-")[0]


def site_key(site: str, dn: str) -> str:
    """Unique key for an object across sites (the same DN exists on every APIC)."""
    return f"{site}:{dn}" if site else dn


def configured_sites() -> list[tuple[str, str]]:
    """[(name, url)] of the enabled APIC sites (Sites page; .env before the page is loaded)."""
    from app import sites

    return [(x.name, x.url) for x in sites.current("apic")]


def _site_cfg(name: str, url: str):
    from dataclasses import replace

    from app import sites

    cfg = sites.get("apic", name)
    return sites.SiteCfg("apic", name, url) if cfg is None else replace(cfg, url=url)


def apic_credentials(site: str) -> dict:
    from app import sites

    cfg = sites.get("apic", site) or sites.SiteCfg("apic", site, "")
    return sites.credentials(cfg)


class ApicClient:
    def __init__(self, client: ReadOnlyClient, site: str = ""):
        self._c = client
        self.site = site

    @classmethod
    def for_site(cls, name: str, url: str) -> ApicClient:
        s = get_settings()
        if s.demo_mode:
            return cls(ReadOnlyClient("apic", url, transport=fixtures.mock(fixtures.apic_handler_for(name))), name)
        from app import sites

        cfg = _site_cfg(name, url)
        sec = sites.credentials(cfg)
        auth = ApicSignatureAuth(sec["username"], sec["cert_name"], sec["private_key_pem"])
        return cls(ReadOnlyClient("apic", url, auth=auth, verify=sites.verify(cfg)), name)

    @classmethod
    def from_settings(cls) -> ApicClient:
        """The first configured site (single-site callers)."""
        return cls.for_site(*configured_sites()[0])

    def _key(self) -> str:
        http = getattr(self._c, "_http", None)
        return f"{self.site}|{getattr(http, 'base_url', '') or id(self)}"

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        """Every APIC request goes through the cluster's gate (MAMBA_APIC_MAX_CONCURRENT in flight)."""
        loop_gate = _GATES.get(self._key())
        if loop_gate is None or getattr(loop_gate, "_loop", None) not in (None, asyncio.get_running_loop()):
            loop_gate = _GATES[self._key()] = asyncio.Semaphore(max(1, get_settings().apic_max_concurrent))
        async with loop_gate:
            STATS["requests"] += 1
            return await self._c.get_json(path, params)

    async def _cached(self, what: str, fn) -> Any:
        """Identical reads within MAMBA_APIC_CACHE_S (and ones already in flight) share one result instead
        of hitting the APIC again; chats, watcher jobs and MCP clients all go through here."""
        ttl = get_settings().apic_cache_s
        if ttl <= 0:
            return await fn()
        key = (self._key(), what)
        now = time.monotonic()
        hit = _CACHE.get(key)
        if hit and now - hit[0] < ttl and not (hit[1].done() and hit[1].exception()):
            try:
                same_loop = hit[1].get_loop() is asyncio.get_running_loop()
            except RuntimeError:
                same_loop = False
            if same_loop:
                STATS["cache_hits"] += 1
                return await asyncio.shield(hit[1])
        fut = asyncio.ensure_future(fn())
        _CACHE[key] = (now, fut)
        if len(_CACHE) > 2000:  # drop expired entries now and then
            for k in [k for k, (t, _) in _CACHE.items() if now - t >= ttl]:
                _CACHE.pop(k, None)
        return await asyncio.shield(fut)

    async def _class(self, cls: str, **params: Any) -> list[dict]:
        return await self._cached(cls + json.dumps(params, sort_keys=True),
                                  lambda: self._class_paged(cls, **params))

    async def _class_paged(self, cls: str, **params: Any) -> list[dict]:
        """A class query, paged like the APIC GUI does (page/page-size, stable order by DN), so a large
        fabric never turns into one huge response that times out. Stops at apic_max_objects."""
        s = get_settings()
        size, cap = s.apic_page_size, s.apic_max_objects
        out: list[dict] = []
        page = 0
        while True:
            q = {**params, "page": page, "page-size": size, "order-by": f"{cls}.dn"}
            data = await self._get(f"/api/node/class/{cls}.json", q)
            items = data.get("imdata", [])
            out.extend(items)
            total = int(data.get("totalCount", len(out)) or 0)
            if not items or len(out) >= total or len(items) < size:
                break
            if len(out) >= cap:
                log.warning("APIC %s: %s has %d objects, stopped at %d (MAMBA_APIC_MAX_OBJECTS)",
                            self.site or "-", cls, total, len(out))
                break
            page += 1
        return out

    async def faults(self, severities: tuple[str, ...] = ("critical", "major")) -> list[AciFault]:
        flt = "or(" + ",".join(f'eq(faultInst.severity,"{s}")' for s in severities) + ")"
        items = await self._class("faultInst", **{"query-target-filter": flt})
        return [
            AciFault(code=a.get("code", ""), severity=a.get("severity", ""), dn=a.get("dn", ""),
                     descr=a.get("descr", ""), created=a.get("created", ""), cause=a.get("cause", ""))
            for a in _attrs(items, "faultInst")
            if a.get("lc", "raised") in ("raised", "soaking", "raised-clearing")
        ]

    async def count(self, cls: str, flt: str = "") -> int:
        """How many objects of a class (one small GET, rsp-subtree-include=count): for trends and capacity."""
        q: dict[str, Any] = {"rsp-subtree-include": "count"}
        if flt:
            q["query-target-filter"] = flt

        async def get() -> int:
            data = await self._get(f"/api/node/class/{cls}.json", q)
            for it in data.get("imdata", []):
                if "moCount" in it:
                    return int(it["moCount"]["attributes"].get("count", 0))
            return int(data.get("totalCount", 0) or 0)
        return await self._cached(f"count:{cls}:{flt}", get)

    async def fabric_health(self) -> dict[str, int]:
        items = await self._class("fabricHealthTotal")
        return {a["dn"]: int(a.get("cur", 0)) for a in _attrs(items, "fabricHealthTotal")}

    async def fabric_nodes(self) -> list[dict]:
        """Controllers, spines and leaves with pod, model, software version and fabric state."""
        out = []
        for a in _attrs(await self._class("fabricNode"), "fabricNode"):
            pod = a.get("dn", "").split("/")[1].removeprefix("pod-") if a.get("dn", "").count("/") >= 2 else ""
            out.append({**{k: a.get(k, "") for k in ("id", "name", "role", "model", "version", "fabricSt",
                                                       "serial", "address", "dn")}, "pod": pod})
        return sorted(out, key=lambda n: (n["pod"], n["role"], n["name"]))

    async def tenants(self) -> list[str]:
        return [a["name"] for a in _attrs(await self._class("fvTenant"), "fvTenant")]

    async def epgs(self) -> list[dict]:
        return _attrs(await self._class("fvAEPg"), "fvAEPg")

    async def bridge_domains(self) -> list[dict]:
        return _attrs(await self._class("fvBD"), "fvBD")

    async def networks(self) -> dict[str, list[dict]]:
        """Tenants, VRFs, bridge domains, the VRF of each bridge domain and the subnets (for the network map)."""
        return {k: _attrs(await self._class(k), k) for k in ("fvTenant", "fvCtx", "fvBD", "fvRsCtx", "fvSubnet")}

    async def contracts(self) -> list[Contract]:
        raw = await self._class("vzBrCP", **{"rsp-subtree": "full", "rsp-subtree-class": "vzSubj,vzRsSubjFiltAtt"})
        out: dict[str, Contract] = {}
        for item in raw:
            mo = item.get("vzBrCP", {})
            a = mo.get("attributes", {})
            filters: list[str] = []
            for subj in mo.get("children", []):
                for ch in subj.get("vzSubj", {}).get("children", []):
                    f = ch.get("vzRsSubjFiltAtt", {}).get("attributes", {}).get("tnVzFilterName")
                    if f:
                        filters.append(f)
            out[a["name"]] = Contract(name=a["name"], dn=a["dn"], tenant=_tenant_of(a["dn"]),
                                      filters=sorted(set(filters)))
        for rel, attr in (("fvRsProv", "providers"), ("fvRsCons", "consumers")):
            for r in _attrs(await self._class(rel), rel):
                c = out.get(r.get("tnVzBrCPName", ""))
                if c:
                    getattr(c, attr).append(_epg_of(r["dn"]))
        return list(out.values())

    async def audit_log(self, since: str, limit: int = 300) -> list[dict]:
        """Configuration changes (aaaModLR) since an APIC timestamp, newest first: who, when, what
        object, created/modified/deleted and the attribute changes. One page: `limit` newest."""
        q = {"query-target-filter": f'gt(aaaModLR.created,"{since}")', "order-by": "aaaModLR.created|desc",
             "page": 0, "page-size": limit}
        data = await self._cached("aaaModLR" + json.dumps(q, sort_keys=True),
                                  lambda: self._get("/api/node/class/aaaModLR.json", q))
        keep = ("created", "user", "ind", "affected", "descr", "changeSet", "trig", "id")
        rows = [{k: a.get(k, "") for k in keep} for a in _attrs(data.get("imdata", []), "aaaModLR")]
        floor = _ts(since)
        rows = [r for r in rows if _ts(r["created"]) > floor]  # also if the filter was ignored
        return sorted(rows, key=lambda r: _ts(r["created"]), reverse=True)[:limit]

    async def find_endpoint(self, ip_or_mac: str) -> list[dict]:
        key = "mac" if ":" in ip_or_mac and ip_or_mac.count(":") == 5 else "ip"
        items = await self._class("fvCEp", **{"query-target-filter": f'eq(fvCEp.{key},"{ip_or_mac}")'})
        return _attrs(items, "fvCEp")

    async def vmm(self) -> dict[str, Any]:
        """VMware VMM integration as APIC sees it (no vCenter credentials, same signed GETs): domains,
        vCenter controllers, ESXi hosts and the leaf ports they are learned behind (LLDP/CDP), VMs, the
        port groups pushed for each EPG, and which VM sits in which EPG on which host and leaf path."""
        out: dict[str, Any] = {k: _attrs(await self._class(k), k)
                               for k in ("vmmDomP", "compCtrlr", "compHv", "hvsAdj", "compVm", "vmmEpPD")}
        out["fvRsDomAtt"] = [a for a in _attrs(await self._class(
            "fvRsDomAtt", **{"query-target-filter": 'wcard(fvRsDomAtt.tDn,"uni/vmmp-")'}), "fvRsDomAtt")
            if a.get("tDn", "").startswith("uni/vmmp-")]
        # only endpoints learned through VMM (filtered on the APIC: never a dump of every endpoint)
        eps = await self._class("fvCEp", **{"query-target-filter": 'wcard(fvCEp.lcC,"vmm")', "rsp-subtree": "children",
                                            "rsp-subtree-class": "fvRsToVm,fvRsHyper,fvRsCEpToPathEp"})
        rows = []
        for item in eps:
            mo = item.get("fvCEp", {})
            rel = {k: c[k]["attributes"].get("tDn", "") for c in mo.get("children", []) for k in c}
            if rel.get("fvRsToVm"):
                rows.append({**mo.get("attributes", {}), "vm_dn": rel["fvRsToVm"], "hv_dn": rel.get("fvRsHyper", ""),
                             "path": rel.get("fvRsCEpToPathEp", "")})
        out["endpoints"] = rows
        return out

    async def edge(self) -> dict[str, Any]:
        """Where the fabric meets firewalls and routers: L3Outs (VRF, border-leaf paths, addresses, encap),
        BGP peers' live state, L4-L7 devices, deployed service graphs and PBR destinations."""
        return {k: _attrs(await self._class(k), k)
                for k in ("l3extOut", "l3extRsEctx", "l3extRsPathL3OutAtt", "bgpPeerEntry", "vnsLDevVip",
                          "vnsGraphInst", "vnsRedirectDest")}

    async def aclose(self) -> None:
        await self._c.aclose()


def edge_view(raw: dict[str, Any], site: str = "") -> dict[str, Any]:
    """Join the fabric-edge objects per L3Out and list what is broken (BGP down, graph not applied)."""
    def l3o(dn: str) -> str:
        return dn.split("/out-", 1)[1].split("/", 1)[0] if "/out-" in dn else ""

    vrf = {l3o(a["dn"]): a.get("tnFvCtxName", "") for a in raw.get("l3extRsEctx", [])}
    l3outs = []
    for o in raw.get("l3extOut", []):
        name = o.get("name", "")
        paths = [f"{_path_name(p.get('tDn', ''))} {p.get('addr', '')} {p.get('encap', '')} "
                 f"({p.get('ifInstT', '')})".strip()
                 for p in raw.get("l3extRsPathL3OutAtt", []) if l3o(p["dn"]) == name]
        l3outs.append({"site": site, "l3out": name, "tenant": _tenant_of(o["dn"]), "vrf": vrf.get(name, ""),
                       "descr": o.get("descr", ""), "paths": paths})
    peers = []
    for p in raw.get("bgpPeerEntry", []):
        m = re.search(r"/node-(\d+)/.*?/dom-([^/]+)/", p.get("dn", ""))
        peers.append({"site": site, "node": f"node-{m.group(1)}" if m else "", "vrf": m.group(2) if m else "",
                      "peer": p.get("addr", ""), "state": p.get("operSt", ""), "type": p.get("type", ""),
                      "last_flap": p.get("lastFlapTs", "")})
    devices = [{"site": site, "device": d.get("name", ""), "tenant": _tenant_of(d["dn"]), "type": d.get("svcType", ""),
                "mode": d.get("funcType", ""), "managed": d.get("managed", ""), "form": d.get("devtype", "")}
               for d in raw.get("vnsLDevVip", [])]
    graphs = [{"site": site, "graph": g.get("graphDn", "").rsplit("AbsGraph-", 1)[-1],
               "contract": g.get("ctrctDn", "").rsplit("brc-", 1)[-1], "state": g.get("configSt", "")}
              for g in raw.get("vnsGraphInst", [])]
    pbr = [{"site": site, "policy": d["dn"].split("svcRedirectPol-", 1)[-1].split("/", 1)[0], "ip": d.get("ip", ""),
            "mac": d.get("mac", ""), "descr": d.get("descr", "")} for d in raw.get("vnsRedirectDest", [])]
    problems = [f"BGP peer {p['peer']} on {p['node']} ({p['vrf']}) is {p['state']}" for p in peers
                if p["state"] and p["state"] != "established"]
    problems += [f"service graph {g['graph']} on contract {g['contract']} is {g['state']}" for g in graphs
                 if g["state"] and g["state"] != "applied"]
    for o in l3outs:
        if len(o["paths"]) == 1:
            problems.append(f"L3Out {o['l3out']} has a single border-leaf path: no redundancy")
    return {"l3outs": l3outs, "bgp_peers": peers, "devices": devices, "service_graphs": graphs, "pbr": pbr,
            "problems": [f"{site}: {p}" if site else p for p in problems]}


_NODE_PATH = re.compile(r"topology/pod-\d+/(?:prot)?paths-([\d-]+)/pathep-")


def _path_name(tdn: str) -> str:
    """topology/pod-1/paths-201/pathep-[eth1/48] -> node-201 eth1/48 (protpaths-101-102 -> node-101-102)."""
    m = _NODE_PATH.search(tdn)
    return f"node-{m.group(1)} {tdn[m.end():].strip('[]')}" if m else tdn


def _epg_name(dn: str) -> str:
    return dn.rsplit("/epg-", 1)[-1] if "/epg-" in dn else dn


def vmm_view(raw: dict[str, Any], site: str = "") -> dict[str, Any]:
    """Join the VMM objects into what an L3 engineer asks: VM -> port group/EPG -> host -> leaf, plus problems."""
    def parent(dn: str, marker: str) -> str:
        return dn.split(marker, 1)[0] if marker in dn else dn

    hv_name = {a["dn"]: a.get("name", "") for a in raw.get("compHv", [])}
    adj: dict[str, list[str]] = {}
    for a in raw.get("hvsAdj", []):
        adj.setdefault(parent(a["dn"], "/if-"), []).append(
            f"{a.get('ifId', '')} -> {a.get('nbrName', '?')} {a.get('nbrDesc', '')} ({a.get('proto', '')})".strip())
    ep_by_vm = {e["vm_dn"]: e for e in raw.get("endpoints", [])}
    pgs = {a.get("epgPKey", ""): a for a in raw.get("vmmEpPD", [])}
    hosts = [{"site": site, "host": a.get("name", ""), "state": a.get("state", ""),
              "controller": parent(a["dn"], "/hv-").rsplit("/", 1)[-1],
              "leaf_neighbours": adj.get(a["dn"], [])} for a in raw.get("compHv", [])]
    vms = []
    for a in raw.get("compVm", []):
        ep = ep_by_vm.get(a["dn"], {})
        epg = ep.get("dn", "").split("/cep-")[0]
        vms.append({"site": site, "vm": a.get("name", ""), "power": a.get("state", ""),
                    "host": hv_name.get(ep.get("hv_dn", ""), ""), "ip": ep.get("ip", ""), "mac": ep.get("mac", ""),
                    "epg": _epg_name(epg) if epg else "", "tenant": _tenant_of(epg) if epg else "",
                    "encap": ep.get("encap", ""), "leaf_path": ep.get("path", "")})
    portgroups = [{"site": site, "port_group": a.get("name", ""), "epg": _epg_name(a.get("epgPKey", "")),
                   "tenant": _tenant_of(a.get("epgPKey", "")),
                   "encap": a.get("encap", ""), "domain": parent(a["dn"], "/eppd-").rsplit("dom-", 1)[-1]}
                  for a in raw.get("vmmEpPD", [])]
    problems: list[str] = []
    for c in raw.get("compCtrlr", []):
        if c.get("operSt", "online") != "online":
            problems.append(f"vCenter {c.get('hostOrIp') or c.get('name')} is {c.get('operSt')} in APIC: "
                            "VMM inventory and port groups are stale")
    for h in hosts:
        if not h["leaf_neighbours"]:
            on = [v["vm"] for v in vms if v["host"] == h["host"]]
            problems.append(f"host {h['host']} has no LLDP/CDP leaf neighbour: ACI cannot place it behind a leaf, "
                            "so EPGs with on-demand (lazy) immediacy never deploy for its VMs"
                            + (f" ({', '.join(on)})" if on else ""))
    for d in raw.get("fvRsDomAtt", []):
        epg = d["dn"].split("/rsdomAtt-")[0]
        if epg not in pgs:
            problems.append(f"EPG {_epg_name(epg)} ({_tenant_of(epg)}) is attached to VMM domain "
                            f"{d['tDn'].rsplit('dom-', 1)[-1]} but no port group exists for it in vCenter")
    for v in vms:
        if v["power"] == "poweredOn" and v["epg"] and not v["leaf_path"]:
            problems.append(f"VM {v['vm']} ({v['ip'] or v['mac']}) in {v['epg']} has no leaf path: "
                            "not reachable through the fabric")
    return {"domains": [{"site": site, "domain": a.get("name", ""), "encap_mode": a.get("encapMode", "")}
                        for a in raw.get("vmmDomP", [])],
            "controllers": [{"site": site, "vcenter": c.get("hostOrIp", ""), "state": c.get("operSt", ""),
                             "version": c.get("version", ""), "datacenter": c.get("rootContName", ""),
                             "domain": c.get("domName", "")} for c in raw.get("compCtrlr", [])],
            "hosts": hosts, "vms": vms, "port_groups": portgroups,
            "problems": [f"{site}: {p}" if site else p for p in problems]}


class ApicFabric:
    """All configured APIC clusters behind one read-only interface.

    Results carry a `site` (empty when only one site is configured, so single-site
    output stays unchanged). A site that fails is skipped and recorded in `errors`.
    """

    def __init__(self, clients: list[ApicClient]):
        self.clients = clients
        self.multi = len(clients) > 1
        self.errors: dict[str, str] = {}

    @classmethod
    def from_settings(cls, only: str | None = None) -> ApicFabric:
        sites = configured_sites()
        if only:
            sites = [x for x in sites if x[0].lower() == only.lower()]
            if not sites:
                known = ", ".join(n for n, _ in configured_sites())
                raise ValueError(f"unknown APIC site {only!r}; configured: {known}")
        fab = cls([])
        for name, url in sites:
            try:
                fab.clients.append(ApicClient.for_site(name, url))
            except Exception as exc:  # missing credentials for one site must not hide the others
                log.warning("APIC site %s not usable: %s", name, exc)
                fab.errors[name] = f"credentials: {exc}"[:200]
        fab.multi = len(configured_sites()) > 1  # keep site labels even when filtered to one site
        return fab

    @classmethod
    def wrap(cls, apic: ApicClient | ApicFabric | None) -> ApicFabric:
        if apic is None:
            return cls.from_settings()
        return apic if isinstance(apic, ApicFabric) else cls([apic])

    @property
    def sites(self) -> list[str]:
        return [c.site for c in self.clients] + [n for n in self.errors if n not in {c.site for c in self.clients}]

    def _tag(self, c: ApicClient) -> str:
        return c.site if self.multi else ""

    async def _each(self, fn) -> list[tuple[str, Any]]:
        async def one(c: ApicClient):
            try:
                return self._tag(c), await fn(c)
            except Exception as exc:
                log.warning("APIC site %s read failed: %s", c.site, exc)
                self.errors[c.site or "main"] = f"{type(exc).__name__}: {exc}"[:200]
                return None
        return [r for r in await asyncio.gather(*(one(c) for c in self.clients)) if r is not None]

    async def faults(self, severities: tuple[str, ...] = ("critical", "major")) -> list[AciFault]:
        out = []
        for site, fs in await self._each(lambda c: c.faults(severities)):
            for f in fs:
                f.site = site
                out.append(f)
        return out

    async def counts(self, cls: str, flt: str = "") -> dict[str, int]:
        """Per site: {site or "": count}. Unreachable sites are left out (and listed in .errors)."""
        return {site: n for site, n in await self._each(lambda c: c.count(cls, flt))}

    async def fabric_health(self) -> dict[str, int]:
        res = await self._each(lambda c: c.fabric_health())
        return {site_key(site, dn): v for site, h in res for dn, v in h.items()}

    async def fabric_nodes(self) -> list[dict]:
        return [{**n, "site": site} for site, ns in await self._each(lambda c: c.fabric_nodes()) for n in ns]

    async def _dicts(self, method: str) -> list[dict]:
        return [{**x, "site": site} for site, xs in await self._each(lambda c: getattr(c, method)()) for x in xs]

    async def tenants(self) -> list[str]:
        return sorted({t for _, ts in await self._each(lambda c: c.tenants()) for t in ts})

    async def epgs(self) -> list[dict]:
        return await self._dicts("epgs")

    async def bridge_domains(self) -> list[dict]:
        return await self._dicts("bridge_domains")

    async def contracts(self) -> list[Contract]:
        out = []
        for site, cs in await self._each(lambda c: c.contracts()):
            for c in cs:
                c.site = site
                out.append(c)
        return out

    async def audit_log(self, since: str, limit: int = 300) -> list[dict]:
        rows = [{**r, "site": site} for site, rs in await self._each(lambda c: c.audit_log(since, limit)) for r in rs]
        return sorted(rows, key=lambda r: _ts(r["created"]), reverse=True)  # one timeline across sites

    async def find_endpoint(self, ip_or_mac: str) -> list[dict]:
        return [{**e, "site": site} for site, es in await self._each(lambda c: c.find_endpoint(ip_or_mac)) for e in es]

    async def edge(self) -> dict[str, Any]:
        """edge_view() of every site, merged."""
        keys = ("l3outs", "bgp_peers", "devices", "service_graphs", "pbr", "problems")
        out: dict[str, Any] = {k: [] for k in keys}
        for site, raw in await self._each(lambda c: c.edge()):
            for k, v in edge_view(raw, site).items():
                out[k].extend(v)
        return out

    async def vmm(self) -> dict[str, Any]:
        """vmm_view() of every site, merged."""
        out: dict[str, Any] = {k: [] for k in ("domains", "controllers", "hosts", "vms", "port_groups", "problems")}
        for site, raw in await self._each(lambda c: c.vmm()):
            for k, v in vmm_view(raw, site).items():
                out[k].extend(v)
        return out

    async def aclose(self) -> None:
        for c in self.clients:
            await c.aclose()
