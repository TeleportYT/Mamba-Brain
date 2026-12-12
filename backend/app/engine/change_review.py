"""Change review: the team pastes a planned change; The Watcher checks it against live state before the window.

Read-only, like everything else. Two layers:

1. `analyze()` (deterministic, seconds): finds what the change touches (nodes, interfaces, EPGs, BDs,
   contracts, VMs, virtual services, IPs) by matching the text against the live inventory, then looks at what
   depends on each target right now and returns findings with a level (high / medium / low / info):
   * a border leaf whose L3Out peer on the other border leaf is already down (the change cuts the path)
   * ESXi hosts that sit only behind the target leaf, VMs on them
   * open critical alerts or a recent change on the target, a fault that "was seen before" there
   * EPGs/contracts with live endpoints or VMs, pools whose members would go away
   * a destructive action, no rollback in the plan, a planned time outside the change windows
   The risk is the highest finding level.
2. The Watcher writes the review from those findings and its tools (`run()`), like a senior peer would.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.events import get_bus

log = logging.getLogger("mamba.change_review")
LEVELS = ["info", "low", "medium", "high"]
DESTRUCTIVE = re.compile(r"\b(delete|remov\w*|shut\w*|disabl\w*|reload|reboot|decommission\w*|upgrad\w*|replac\w*|"
                         r"migrat\w*|move|רסט|מחיק\w*|כיבוי|הסר\w*|שדרוג)\b", re.I)
ROLLBACK = re.compile(r"\b(roll ?back|back ?out|revert|undo|fallback|חזרה|גלגול לאחור|רולבק)\b", re.I)
IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
PORT = re.compile(r"\beth\d+/\d+(?:/\d+)?\b", re.I)
NODE_ID = re.compile(r"\bnode[- ]?(\d{3,4})\b", re.I)


@dataclass
class Finding:
    level: str
    what: str
    target: str = ""


@dataclass
class Impact:
    risk: str = "low"
    targets: dict[str, list[str]] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    destructive: bool = False
    has_rollback: bool = False
    in_window: bool | None = None

    def add(self, level: str, what: str, target: str = "") -> None:
        if not any(f.what == what for f in self.findings):
            self.findings.append(Finding(level, what, target))

    def finish(self) -> Impact:
        self.findings.sort(key=lambda f: -LEVELS.index(f.level))
        top = self.findings[0].level if self.findings else "low"
        self.risk = top if top != "info" else "low"
        return self

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _has(text: str, name: str) -> bool:
    return bool(name) and re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I) is not None


async def _safe(coro, default):
    try:
        return await coro
    except Exception as exc:  # one unreachable system must not stop the review
        log.warning("change review: %s", exc)
        return default


async def analyze(session: AsyncSession, text: str, planned_at: datetime | None, apic: Any, avi: Any) -> Impact:
    from app.engine import history
    from app.engine.insights import in_window, parse_windows
    from app.models import Alert, AlertState

    s = get_settings()
    imp = Impact(destructive=bool(DESTRUCTIVE.search(text)), has_rollback=bool(ROLLBACK.search(text)))
    nodes = await _safe(apic.fabric_nodes(), [])
    epgs = await _safe(apic.epgs(), [])
    bds = await _safe(apic.bridge_domains(), [])
    contracts = await _safe(apic.contracts(), [])
    vmm = await _safe(apic.vmm(), {"hosts": [], "vms": [], "port_groups": []})
    edge = await _safe(apic.edge(), {"l3outs": [], "bgp_peers": []})
    vss = await _safe(avi.virtual_services(), []) if avi is not None else []
    pools = await _safe(avi.pools(), []) if avi is not None else []

    # ---- what does the change touch?
    ids = {m.group(1) for m in NODE_ID.finditer(text)}
    t_nodes = [n for n in nodes if n.get("role") in ("leaf", "spine") and (_has(text, n.get("name", "")) or
                                                                          str(n.get("id")) in ids)]
    t_epgs = [e for e in epgs if _has(text, e.get("name", ""))]
    t_bds = [b for b in bds if _has(text, b.get("name", ""))]
    t_contracts = [c for c in contracts if _has(text, c.name)]
    t_vms = [v for v in vmm["vms"] if _has(text, v["vm"])]
    t_hosts = [h for h in vmm["hosts"] if _has(text, h["host"]) or _has(text, h["host"].split(".")[0])]
    t_vs = [v for v in vss if _has(text, v.name)]
    t_l3o = [o for o in edge["l3outs"] if _has(text, o["l3out"])]
    ips = sorted(set(IP.findall(text)))
    ports = sorted({p.lower() for p in PORT.findall(text)})
    imp.targets = {k: v for k, v in {
        "nodes": sorted({f"{n['name']} (node-{n['id']}, {n.get('site', '')})" for n in t_nodes}),
        "interfaces": ports, "epgs": sorted({e["name"] for e in t_epgs}), "bds": sorted({b["name"] for b in t_bds}),
        "contracts": sorted({c.name for c in t_contracts}), "vms": sorted({v["vm"] for v in t_vms}),
        "esxi_hosts": sorted({h["host"] for h in t_hosts}), "virtual_services": sorted({v.name for v in t_vs}),
        "l3outs": sorted({o["l3out"] for o in t_l3o}), "ips": ips}.items() if v}
    if not imp.targets:
        imp.add("medium", "The plan names nothing The Watcher can find in the live inventory (no node, EPG, BD, "
                "contract, VM, host, VS, L3Out or IP): impact can't be checked. Name the exact objects.")

    # ---- the plan itself
    if imp.destructive and not imp.has_rollback:
        imp.add("medium", "Destructive or disruptive step, and the plan has no rollback: write how to undo it "
                "and how long that takes.")
    elif not imp.has_rollback:
        imp.add("low", "No rollback written in the plan.")
    if planned_at is not None and s.change_windows.strip():
        local = planned_at.astimezone(ZoneInfo(s.tz))
        imp.in_window = in_window(local, parse_windows(s.change_windows))
        if not imp.in_window:
            imp.add("medium", f"Planned for {local:%a %d %b %H:%M} ({s.tz}), outside the change windows "
                    f"({s.change_windows}).")

    # ---- nodes: redundancy at the fabric edge, hosts behind the leaf, health
    for n in t_nodes:
        nid, site, name = f"node-{n['id']}", n.get("site", ""), n["name"]
        if n.get("fabricSt", "active") != "active":
            imp.add("medium", f"{name} is already {n.get('fabricSt')}: understand why before changing it.", name)
        for o in edge["l3outs"]:
            if o["site"] != site or not any(p.startswith(nid + " ") for p in o["paths"]):
                continue
            mine = [p for p in edge["bgp_peers"] if p["site"] == site and p["node"] == nid]
            others = [p for p in edge["bgp_peers"] if p["site"] == site and p["node"] != nid
                      and any(x.startswith(p["node"] + " ") for x in o["paths"])]
            up_elsewhere = [p for p in others if p["state"] == "established"]
            if others and not up_elsewhere:
                down = ", ".join(f"{p['node']} peer {p['peer']} {p['state']}" for p in others)
                imp.add("high", f"{name} carries L3Out {o['tenant']}/{o['l3out']} ({o['descr'] or 'external'}) and "
                        f"the other border leaf is already down ({down}): this change cuts the path to it. Fix the "
                        "other side first.", name)
            elif mine:
                imp.add("low", f"{name} carries L3Out {o['l3out']}; traffic should move to "
                        f"{', '.join(p['node'] for p in up_elsewhere)} (check BGP converges).", name)
        leaf_names = {name.lower(), nid}
        down_leaves = {x["name"].lower() for x in nodes if x.get("site") == site and x.get("role") == "leaf"
                       and x.get("fabricSt", "active") != "active"}
        for h in vmm["hosts"]:
            if h.get("site", site) != site:
                continue
            via = [x for x in h["leaf_neighbours"] if any(ln in x.lower() for ln in leaf_names)]
            if not via:
                continue
            rest = [x for x in h["leaf_neighbours"] if x not in via]
            alive = [x for x in rest if not any(f" {d} " in f" {x.lower()} " for d in down_leaves)]
            on = [v["vm"] for v in vmm["vms"] if v["host"] == h["host"]]
            if not alive:
                why = (f"its other uplink is on a leaf that is not active ({'; '.join(rest)})" if rest
                       else f"it sits only behind {name} ({'; '.join(via)})")
                imp.add("high", f"ESXi host {h['host']}: {why}, so its VMs lose the fabric "
                        f"({', '.join(on) or 'no VMs listed'}).", name)
            else:
                imp.add("info", f"ESXi host {h['host']} is dual-homed ({len(h['leaf_neighbours'])} uplinks, "
                        f"{len(via)} on {name}): expect a failover, not an outage.", name)

    # ---- policy objects in use
    for e in t_epgs:
        vms = [v["vm"] for v in vmm["vms"] if v["epg"] == e["name"] and v["power"] == "poweredOn"]
        cons = [c.name for c in contracts if any(e["name"] in x for x in c.providers + c.consumers)]
        if vms or cons:
            imp.add("high" if imp.destructive else "medium",
                    f"EPG {e['name']} is in use: {len(vms)} running VM(s) {', '.join(vms[:6])}"
                    + (f"; contracts {', '.join(sorted(set(cons)))}" if cons else ""), e["name"])
    for c in t_contracts:
        if c.providers and c.consumers:
            imp.add("high" if imp.destructive else "medium",
                    f"Contract {c.name} links {', '.join(_short(x) for x in c.consumers)} -> "
                    f"{', '.join(_short(x) for x in c.providers)} (filters {', '.join(c.filters) or '-'}): "
                    "traffic between them depends on it.", c.name)
    for v in t_vs:
        pool = next((p for p in pools if f"/api/pool/{p.uuid}" == v.pool_ref), None)
        if pool and pool.servers_up <= 1:
            imp.add("high" if imp.destructive else "medium",
                    f"VS {v.name}: pool {pool.name} has {pool.servers_up}/{len(pool.members)} members up, no slack.",
                    v.name)
    for ip in ips[:8]:
        in_pools = [p for p in pools if ip in [m.split(":")[0] for m in p.members]]
        for p in in_pools:
            if p.servers_up <= 1:
                imp.add("high" if imp.destructive else "medium", f"{ip} is in pool {p.name}, which has "
                        f"{p.servers_up}/{len(p.members)} members up: taking it out leaves nothing.", ip)
            else:
                imp.add("low", f"{ip} is a member of pool {p.name} ({p.servers_up}/{len(p.members)} up): "
                        "disable it in the pool first.", ip)
        eps = await _safe(apic.find_endpoint(ip), [])
        vms = [v["vm"] for v in vmm["vms"] if v.get("ip") == ip]
        for e in eps[:2]:
            imp.add("info", f"{ip} is learned in the fabric: {e.get('site', '')} EPG {_short(e.get('dn', ''))} "
                    f"encap {e.get('encap', '')}" + (f", VM {', '.join(vms)}" if vms else "") + ".", ip)
        if not (in_pools or eps or vms):
            imp.add("low", f"{ip} is not seen in fabric endpoints, LB pools or VMs: check it is the right address.",
                    ip)

    # ---- what is already going on there: alerts, recent changes, history
    keys = [x.split(" (")[0] for xs in imp.targets.values() for x in xs]
    keys += [f"node-{n['id']}" for n in t_nodes]
    alerts = (await session.exec(select(Alert).where(Alert.state == AlertState.verified))).all()
    for a in alerts:
        if any(k and (k.lower() in (a.object_dn or "").lower() or k.lower() in a.title.lower()) for k in keys):
            imp.add("medium", f"Open {a.severity} alert on a target: {a.title} ({a.object_dn}).", a.object_dn)
            for m in await history.for_alert(session, a, k=1):
                imp.add("info", "Seen before: " + history.describe(m), a.object_dn)
    since = (datetime.now(UTC) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    for ch in (await _safe(apic.audit_log(since, limit=200), []))[:200]:
        aff = f"{ch.get('affected', '')} {ch.get('descr', '')}".lower()
        hit = next((k for k in keys if k and k.lower() in aff), None)
        if hit:
            imp.add("low", f"Changed in the last 24 h: {ch.get('user', '?')} {ch.get('ind', '')} "
                    f"{ch.get('affected', '')} at {ch.get('created', '')[:16]}.", hit)
    return imp.finish()


def _short(dn: str) -> str:
    return dn.rsplit("/epg-", 1)[-1].split("/", 1)[0] if "/epg-" in dn else dn


def render(imp: Impact) -> str:
    lines = [f"Deterministic risk: {imp.risk.upper()}"]
    if imp.targets:
        lines.append("Touches: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in imp.targets.items()))
    lines += [f"- [{f.level}] {f.what}" for f in imp.findings]
    return "\n".join(lines)


REVIEW_RULES = (
    "You are reviewing a planned change for the Mamba L3 team before its window. Do not make or suggest making "
    "the change yourself: you are read-only. Use the impact analysis below (from live state) and your tools for "
    "anything it leaves open. Answer in this order: 'RISK: LOW|MEDIUM|HIGH' on the first line (never lower than "
    "the deterministic risk unless a tool proves a finding wrong, and say which), then Impact (what breaks or "
    "fails over, with citations), Pre-checks to run right before the window, Gaps in the plan (rollback, order, "
    "missing steps), and Questions for the change owner. Be brief and specific."
)


async def run(review_id: int) -> None:
    """Analyze, then have The Watcher write the review. Stores both on the ChangeReview row."""
    from app import metrics
    from app.connectors.aci_apic import ApicFabric
    from app.connectors.avi_lb import AviClient
    from app.db import session_scope
    from app.engine.reasoning import Reasoner, close_clients
    from app.models import ChangeReview

    t0, started = time.perf_counter(), time.monotonic()
    apic, avi = ApicFabric.from_settings(), AviClient.from_settings()
    try:
        async with session_scope() as session:
            row = await session.get(ChangeReview, review_id)
            if row is None:
                return
            imp = await analyze(session, row.text, row.planned_at, apic, avi)
            row.risk, row.impact, row.status = imp.risk, imp.as_dict(), "reviewing"
            session.add(row)
            await session.commit()
            text = row.text
        await get_bus().publish("change_review.analyzed", {"id": review_id, "risk": imp.risk})
        out: list[str] = []
        error = ""
        async with session_scope() as session:
            r = Reasoner(session)  # its own clients; close_clients closes them
            try:
                prompt = (f"{REVIEW_RULES}\n\nPLANNED CHANGE:\n{text}\n\n"
                          f"IMPACT ANALYSIS (live, read-only):\n{render(imp)}")
                async for ev in r.run(prompt):
                    if ev["type"] == "token":
                        out.append(ev["text"])
                    elif ev["type"] == "error":
                        error = str(ev.get("message", "error"))
            finally:
                await close_clients(r)
            await metrics.record(session, r, source="change_review", username=f"change:{review_id}",
                                 started=started, error=error)
        async with session_scope() as session:
            row = await session.get(ChangeReview, review_id)
            if row is not None:
                row.review = "".join(out).strip() or error
                row.status = "error" if error and not out else "done"
                row.duration_ms = int((time.perf_counter() - t0) * 1000)
                session.add(row)
                await session.commit()
    except Exception as exc:
        log.exception("change review %s failed", review_id)
        async with session_scope() as session:
            row = await session.get(ChangeReview, review_id)
            if row is not None:
                row.status, row.review = "error", f"{type(exc).__name__}: {exc}"
                session.add(row)
                await session.commit()
    finally:
        await apic.aclose()
        await avi.aclose()
    await get_bus().publish("change_review.done", {"id": review_id})
