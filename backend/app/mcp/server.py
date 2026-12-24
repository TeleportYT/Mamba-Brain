"""Remote MCP server (Streamable HTTP) for teammates' Claude Code / Claude Desktop.

Every tool is read-only against infrastructure (annotated readOnlyHint). The
only write is `stage_insight`, which writes a *pending* proposal into the Watcher's
own DB; an admin must approve it before it reaches the knowledge base.

Auth: `Authorization: Bearer <token>` from POST /api/auth/mcp-token.
"""

from __future__ import annotations

import contextvars
import json
from typing import Any

from fastmcp import FastMCP
from mcp.types import ToolAnnotations
from sqlmodel import select

from app.auth.ad_ldap import AuthError, Principal, check_token, decode_token
from app.connectors.aci_apic import ApicFabric, configured_sites
from app.connectors.avi_lb import AviClient
from app.db import session_scope
from app.engine.reasoning import Reasoner, close_clients
from app.events import audit, get_bus
from app.ingestion.embedder import search
from app.models import Alert, AlertState, MemoryProposal, Suggestion, SuggestionStatus

current_principal: contextvars.ContextVar[Principal | None] = contextvars.ContextVar("mcp_user", default=None)

RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)

mcp = FastMCP(
    "The Watcher (Mamba Brain)",
    instructions=(
        "The Watcher is the Mamba DC network team's read-only senior engineer (Cisco ACI, Avi LB, Grafana). "
        "Use ask_the_watcher for "
        "questions that need verification against team standards and live state; use the specific tools for raw "
        "facts. The Watcher cannot change infrastructure. Use stage_insight to propose durable team knowledge "
        "(an admin reviews it)."
    ),
)


def _who() -> str:
    p = current_principal.get()
    return f"mcp:{p.username}" if p else "mcp:anonymous"


async def _log(tool: str, **detail: Any) -> None:
    async with session_scope() as s:
        await audit(s, _who(), f"mcp.{tool}", detail=detail)


@mcp.tool(annotations=RO)
async def ask_the_watcher(question: str) -> dict:
    """Ask The Watcher a question. It verifies your premises against indexed standards/HLDs/runbooks and live
    read-only APIC/Avi/Grafana state, pushes back on risks, and returns an answer with citations.
    Works in Hebrew and English."""
    await _log("ask_the_watcher", question=question[:500])
    import time

    from app import metrics

    async with session_scope() as s:
        r = Reasoner(s)
        answer, cites, error, started = [], [], "", time.monotonic()
        try:
            async for ev in r.run(question):
                if ev["type"] == "token":
                    answer.append(ev["text"])
                elif ev["type"] == "citations":
                    cites = ev["citations"]
                elif ev["type"] == "error":
                    error = str(ev.get("message", "error"))
        finally:
            await close_clients(r)
        await metrics.record(s, r, source="mcp", username=_who().removeprefix("mcp:"), started=started, error=error)
    return {"answer": "".join(answer).strip(),
            "citations": [{"ref": c["ref"], "kind": c["kind"], "title": c["title"],
                           "source": c["source"]} for c in cites]}


@mcp.tool(annotations=RO)
async def search_knowledge(query: str, k: int = 6) -> list[dict]:
    """Hybrid search (meaning + exact keywords such as fault codes, Hebrew + English) over the team's documents,
    the vendor knowledge pack and approved team knowledge. Each hit says how it matched (`via`)."""
    await _log("search_knowledge", query=query[:200])
    async with session_scope() as s:
        hits = await search(s, query, k=min(k, 20))
    from app.engine import versions

    hits = versions.rerank(hits, versions.cached()[0])  # same-product docs for the live release first
    return [{"title": h.title, "path": h.path, "score": round(h.score, 3), "via": h.via, "meta": h.meta,
             "text": h.text[:1500]}
            for h in hits]


@mcp.tool(annotations=RO)
async def get_incident_related(incident_id: int) -> dict:
    """Everything linked to one past incident: its postmortem (if drafted), the runbooks for it, incidents like it
    and the APIC changes recorded around it."""
    from app.engine import postmortem

    await _log("get_incident_related", incident_id=incident_id)
    async with session_scope() as s:
        try:
            return await postmortem.related(s, incident_id)
        except KeyError:
            return {"error": f"no past incident #{incident_id}"}


@mcp.tool(annotations=RO)
async def list_integrations() -> dict:
    """The systems The Watcher can read in this deployment (built-in and config-only), and their tools."""
    from app import integrations

    return integrations.status()


@mcp.tool(annotations=RO)
async def get_critical_alerts() -> list[dict]:
    """Verified critical/major alerts currently shown in the Critical Environment panel (flaps filtered)."""
    async with session_scope() as s:
        rows = (await s.exec(select(Alert).where(Alert.state == AlertState.verified))).all()
    return [{"source": a.source, "severity": a.severity, "title": a.title, "object": a.object_dn,
             "detail": a.detail, "verification": a.verification, "since": a.first_seen.isoformat()} for a in rows]


@mcp.tool(annotations=RO)
async def get_correlated_incidents() -> list[dict]:
    """Open alerts grouped into incidents (shared node, interface, BD/EPG, VS or pool, close in time), with
    the APIC configuration changes made shortly before each one on the same objects as possible triggers."""
    from app.engine.correlate import cached

    async with session_scope() as s:
        incidents, _stale = await cached(s)
    return [{**i.__dict__, "correlated": i.correlated} for i in incidents]


@mcp.tool(annotations=RO)
async def get_network_map(name: str = "", kind: str = "", inside: str = "") -> str:
    """The team's map of sites, networks, VRFs and subnets: what sits inside what, and what a person confirmed,
    corrected or ruled out. Filter by `name` (or a subnet/IP), `kind` (site, network, vrf, subnet) or `inside`."""
    from app.engine import topology

    async with session_scope() as s:
        return await topology.describe(s, name, kind, inside)


def _site_errors(apic: ApicFabric) -> list[dict]:
    return [{"site": k, "error": v} for k, v in apic.errors.items()]


@mcp.tool(annotations=RO)
async def list_aci_sites() -> list[dict]:
    """The configured ACI sites (one APIC cluster each). Use a name as the `site` filter of the other ACI tools."""
    return [{"site": n, "apic_url": u} for n, u in configured_sites()]


@mcp.tool(annotations=RO)
async def get_aci_faults(contains: str = "", site: str = "") -> list[dict]:
    """Live critical/major APIC faults across all ACI sites (or one `site`), optionally filtered by a DN
    substring (e.g. 'node-101', 'BD_APP'). Each result names its site; unreachable sites are listed as errors."""
    apic = ApicFabric.from_settings(site or None)
    try:
        faults = await apic.faults()
    finally:
        await apic.aclose()
    return [f.__dict__ for f in faults if contains.lower() in f.dn.lower()] + _site_errors(apic)


@mcp.tool(annotations=RO)
async def get_aci_contracts(epg_or_contract: str = "", site: str = "") -> list[dict]:
    """Live APIC contracts with filters, provider and consumer EPGs, across all ACI sites (or one `site`).
    Filter by EPG or contract name substring."""
    apic = ApicFabric.from_settings(site or None)
    try:
        cs = await apic.contracts()
    finally:
        await apic.aclose()
    q = epg_or_contract.lower()
    return [c.__dict__ for c in cs if not q or q in json.dumps(c.__dict__).lower()] + _site_errors(apic)


@mcp.tool(annotations=RO)
async def get_aci_fabric_inventory(site: str = "") -> list[dict]:
    """Live fabric inventory of every ACI site (or one `site`): each controller, spine and leaf with site, pod,
    model, software version and state."""
    apic = ApicFabric.from_settings(site or None)
    try:
        return await apic.fabric_nodes() + _site_errors(apic)
    finally:
        await apic.aclose()


@mcp.tool(annotations=RO)
async def get_aci_fabric_edge(site: str = "") -> dict:
    """Where the fabric meets firewalls and routers: L3Outs (VRF, border-leaf paths, addresses), live BGP peer
    state, L4-L7 devices, deployed service graphs, PBR destinations and edge problems."""
    apic = ApicFabric.from_settings(site or None)
    try:
        return await apic.edge()
    finally:
        await apic.aclose()


@mcp.tool(annotations=RO)
async def get_aci_vmm(name_contains: str = "", site: str = "") -> dict:
    """VMware vCenter as the ACI VMM integration sees it (read through APIC): VMM domains, vCenter state, ESXi
    hosts with the leaf ports they sit behind, VMs (IP, MAC, EPG, host, leaf path), port groups, and VMM
    problems. `name_contains` filters VMs, hosts and port groups by any field (name, IP, EPG)."""
    apic = ApicFabric.from_settings(site or None)
    try:
        v = await apic.vmm()
    finally:
        await apic.aclose()
    if name_contains:
        n = name_contains.lower()
        for k in ("hosts", "vms", "port_groups"):
            v[k] = [r for r in v[k] if any(n in str(x).lower() for x in r.values())]
    return v


@mcp.tool(annotations=RO)
async def review_planned_change(change: str) -> dict:
    """Risk and impact of a planned change, from live state (read-only, nothing is changed): the objects it
    touches, findings per level (high/medium/low/info) such as a border leaf whose other BGP peer is down,
    single-homed ESXi hosts, EPGs in use, open alerts, recent changes and a missing rollback."""
    from app.engine import change_review

    apic, avi = ApicFabric.from_settings(), AviClient.from_settings()
    try:
        async with session_scope() as s:
            return (await change_review.analyze(s, change, None, apic, avi)).as_dict()
    finally:
        await apic.aclose()
        await avi.aclose()


@mcp.tool(annotations=RO)
async def get_aci_epgs_and_bds(tenant: str = "", site: str = "") -> list[dict]:
    """Live tenants, application profiles, EPGs and bridge domains on every ACI site (or one `site`),
    optionally for one `tenant`. One row per EPG or BD, each with its site."""
    apic = ApicFabric.from_settings(site or None)
    try:
        epgs, bds = await apic.epgs(), await apic.bridge_domains()
    finally:
        await apic.aclose()

    def tn_ap(dn: str) -> tuple[str, str]:
        parts = dn.split("/")
        return (next((x[3:] for x in parts if x.startswith("tn-")), ""),
                next((x[3:] for x in parts if x.startswith("ap-")), ""))

    rows = []
    for e in epgs:
        tn, ap = tn_ap(e.get("dn", ""))
        rows.append({"type": "epg", "site": e.get("site", ""), "tenant": tn, "app_profile": ap,
                     "name": e.get("name", ""), "isolation": e.get("pcEnfPref", ""), "dn": e.get("dn", "")})
    for b in bds:
        rows.append({"type": "bd", "site": b.get("site", ""), "tenant": tn_ap(b.get("dn", ""))[0],
                     "name": b.get("name", ""), "unicast_routing": b.get("unicastRoute", ""),
                     "arp_flood": b.get("arpFlood", ""), "dn": b.get("dn", "")})
    if tenant:
        rows = [r for r in rows if r["tenant"].lower() == tenant.lower()]
    return rows + _site_errors(apic)


@mcp.tool(annotations=RO)
async def get_aci_recent_changes(hours: int = 24, contains: str = "", user: str = "", site: str = "") -> list[dict]:
    """Configuration changes from the APIC audit log of every ACI site (or one `site`), newest first: who,
    when, which object, created/modified/deleted and old -> new values. Filter by object/description
    substring or user."""
    from datetime import UTC, datetime, timedelta

    since = (datetime.now(UTC) - timedelta(hours=max(1, min(hours, 168)))).strftime("%Y-%m-%dT%H:%M:%S")
    apic = ApicFabric.from_settings(site or None)
    try:
        rows = await apic.audit_log(since)
    finally:
        await apic.aclose()
    c, u = contains.lower(), user.lower()
    return [r for r in rows if c in f"{r['affected']} {r['descr']} {r['changeSet']}".lower()
            and u in r["user"].lower()] + _site_errors(apic)


@mcp.tool(annotations=RO)
async def get_ndo_orchestration(tenant: str = "", name_contains: str = "") -> dict:
    """Nexus Dashboard Orchestrator vs each site's APIC for EPGs and BDs: managed by an NDO template (and
    stretched), site-local only, in a template but not deployed, or made by NDO but in no template any more."""
    from app.connectors import ndo

    if not ndo.configured():
        return {"configured": False, "note": "MAMBA_NDO_URL not set: every object is managed per site"}
    n, apic = ndo.NdoClient.from_settings(), ApicFabric.from_settings()
    try:
        objs = await n.objects()
        by_site: dict[str, dict[str, list[dict]]] = {}
        for kind, rows in (("epg", await apic.epgs()), ("bd", await apic.bridge_domains())):
            for x in rows:
                by_site.setdefault(x.get("site", ""), {"epg": [], "bd": []})[kind].append(x)
    finally:
        await n.aclose()
        await apic.aclose()
    own = ndo.compare(objs, by_site)
    t, q = tenant.lower(), name_contains.lower()

    def keep(rows: list[dict]) -> list[dict]:
        return [r for r in rows if t in r["tenant"].lower() and (q in r["name"].lower() or q in r["anp"].lower())][:200]

    return {"configured": True, "managed": keep(own.managed), "not_deployed": keep(own.not_deployed),
            "site_local": keep(own.site_local), "orphaned": keep(own.orphaned), "errors": _site_errors(apic)}


@mcp.tool(annotations=RO)
async def find_aci_endpoint(ip_or_mac: str, site: str = "") -> list[dict]:
    """Where is this IP/MAC learned (site, EPG, encap)? Searches every ACI site unless `site` is given."""
    apic = ApicFabric.from_settings(site or None)
    try:
        return await apic.find_endpoint(ip_or_mac) + _site_errors(apic)
    finally:
        await apic.aclose()


@mcp.tool(annotations=RO)
async def get_avi_virtual_services(name_contains: str = "") -> list[dict]:
    """Live Avi virtual services with oper state, health, VIP and pool."""
    avi = AviClient.from_settings()
    try:
        vss = await avi.virtual_services()
    finally:
        await avi.aclose()
    return [v.__dict__ for v in vss if name_contains.lower() in v.name.lower()]


@mcp.tool(annotations=RO)
async def get_avi_pools(name_contains: str = "") -> list[dict]:
    """Live Avi pools with members and how many are up."""
    avi = AviClient.from_settings()
    try:
        pools = await avi.pools()
    finally:
        await avi.aclose()
    return [p.__dict__ for p in pools if name_contains.lower() in p.name.lower()]


@mcp.tool(annotations=RO)
async def get_avi_certificates(expiring_within_days: int = 60) -> list[dict]:
    """Avi SSL certificates expiring within N days."""
    avi = AviClient.from_settings()
    try:
        certs = await avi.certificates()
    finally:
        await avi.aclose()
    return [{"name": c.name, "cn": c.common_name, "days_left": c.days_left} for c in certs
            if c.days_left is not None and c.days_left <= expiring_within_days]


@mcp.tool(annotations=RO)
async def get_suggestions() -> list[dict]:
    """Open findings from the nightly deep audit (drift, expiring certs, single-member pools, contracts, docs)."""
    async with session_scope() as s:
        rows = (await s.exec(select(Suggestion).where(Suggestion.status == SuggestionStatus.open))).all()
    return [{"id": x.id, "category": x.category, "severity": x.severity, "title": x.title, "detail": x.detail}
            for x in rows]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                      openWorldHint=False))
async def stage_insight(content: str, tags: list[str] | None = None) -> dict:
    """Propose a durable insight (e.g. a gotcha you found, a corrected assumption) for the team knowledge base.
    It is staged as PENDING; a Mamba admin must approve it. Does not touch any network device."""
    p = current_principal.get()
    async with session_scope() as s:
        mp = MemoryProposal(submitted_by=p.username if p else "unknown", content=content[:8000],
                            tags=(tags or [])[:10], source_client="mcp")
        s.add(mp)
        await s.commit()
        await s.refresh(mp)
    await get_bus().publish("memory.proposed", {"id": mp.id, "by": mp.submitted_by})
    return {"staged": True, "id": mp.id, "status": "pending admin approval"}


@mcp.resource("mamba://about")
def about() -> str:
    return ("The Watcher (Mamba Brain): on-prem, strictly read-only AI teammate. Infrastructure connectors "
            "issue HTTP GET only; credentials are read-only service accounts held in OpenBao.")


class McpAuth:
    """ASGI wrapper: bearer-token auth + 'connected client' presence for the UI."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        try:
            if not auth.lower().startswith("bearer "):
                raise AuthError("missing bearer token")
            principal = decode_token(auth[7:])
            await check_token(principal)
        except AuthError as exc:
            body = json.dumps({"error": "unauthorized", "detail": str(exc)}).encode()
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"www-authenticate", b'Bearer realm="mamba"')]})
            await send({"type": "http.response.body", "body": body})
            return
        ua = headers.get("user-agent", "unknown")[:80]
        await get_bus().set_state(f"mcp_client:{principal.username}:{abs(hash(ua)) % 10**8}",
                                  {"user": principal.username, "client": ua}, ttl_s=300)
        token = current_principal.set(principal)
        try:
            await self.app(scope, receive, send)
        finally:
            current_principal.reset(token)
