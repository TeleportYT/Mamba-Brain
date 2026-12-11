"""Multi-step "Verify & Challenge" orchestrator.

  1. PLAN      extract premises + entities from the question (LLM, regex fallback)
  2. RETRIEVE  Hebrew/English KB search (bge-m3 + pgvector)
  3. OBSERVE   read-only live checks against APIC / Avi / Grafana for the entities
  4. CHALLENGE deterministic pre-flight checks (rollback, contract symmetry,
               single-member pools, asymmetric routing, doc drift)
  5. ANSWER    LLM answers ONLY from numbered evidence, in the user's language,
               verdict-first, with explicit pushback and citations

Yields events: trace | token | citations | done. Every step is also published
on the bus so the centre "Mamba Brain" panel can show the live reasoning trace.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import ChatMessage, get_llm, get_settings
from app.connectors.aci_apic import ApicClient
from app.connectors.avi_lb import AviClient
from app.connectors.grafana import GrafanaClient
from app.events import get_bus
from app.ingestion.embedder import search
from app.ingestion.parsers import detect_language

log = logging.getLogger("mamba.reasoning")

SYSTEM_PROMPT = """You are Mamba, a senior data-center network engineer on the team
(Cisco ACI, VMware Avi / NSX ALB, Grafana).
You are a rigorous colleague, not an agreeable assistant.

Rules:
- Treat every premise in the question as a claim to verify. If evidence contradicts it, say so first, plainly.
- Use ONLY the numbered evidence below. Cite as [S#] for documents and [L#] for live read-only state.
  If the evidence is insufficient, say exactly what is missing and which read-only check would settle it.
- Always surface: missing rollback steps, asymmetric routing risk, contract provider/consumer mismatches,
  single-member pools / no redundancy, expiring certificates, and drift between docs and live state.
- You are READ-ONLY. Never claim you changed anything. You may propose a change plan for a human to execute,
  and it must include pre-checks, the change, verification, and rollback.
- Answer in {language}. Keep CLI/object names (EPG, BD, VS, pool names) in their original form.

Format:
**Verdict:** one line: does the premise hold? (Confirmed / Partly / Contradicted / Unverifiable)
**Answer:** the substance, with citations.
**Pushback & risks:** bullet list (omit only if truly none).
**Missing / next read-only checks:** bullet list.
"""

ENTITY_PATTERNS = {
    "epg": re.compile(r"\bEPG[_-][\w-]+", re.I),
    "bd": re.compile(r"\bBD[_-][\w-]+", re.I),
    "contract": re.compile(r"\bC_[\w-]+"),
    "vs": re.compile(r"\bvs-[\w-]+", re.I),
    "pool": re.compile(r"\bpool-[\w-]+", re.I),
    "ip": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "node": re.compile(r"\b(?:border-)?(?:leaf|spine)-?\d+\b", re.I),
    "tenant": re.compile(r"\btn-([\w-]+)|\btenant\s+([\w-]+)", re.I),
}
CHANGE_WORDS = re.compile(
    r"\b(add|remove|delete|change|modify|migrate|move|replace|deploy|disable|enable|shut)\b|"
    r"(להוסיף|להסיר|למחוק|לשנות|להעביר|לכבות|להפעיל|שינוי|מיגרציה)", re.I)
ROLLBACK_WORDS = re.compile(r"rollback|roll back|revert|back[- ]?out|חזרה|רולבק|שחזור", re.I)
FABRIC_WORDS = re.compile(
    r"\b(fabric|pods?|sites?|nodes?|switch(es)?|leaf|leaves|leafs|spines?|inventory|firmware|version|upgrade|"
    r"apic|controller|multi-?pod|multi-?site|dr)\b|(אתר|אתרים|פוד|מתג|מתגים|גרסה|שדרוג|קונטרולר)", re.I)
ROUTING_WORDS = re.compile(r"static route|l3out|pbr|border|bgp|ospf|default gateway|next[- ]hop|ניתוב", re.I)


@dataclass
class Evidence:
    ref: str  # S1 / L1 / C1
    kind: str  # doc | live | challenge
    title: str
    body: str
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class Plan:
    premises: list[str]
    entities: dict[str, list[str]]
    is_change: bool
    language: str


def extract_entities(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, rx in ENTITY_PATTERNS.items():
        vals = set()
        for m in rx.finditer(text):
            vals.add(next((g for g in m.groups() if g), m.group(0)) if m.groups() else m.group(0))
        if vals:
            out[k] = sorted(vals)
    return out


class Reasoner:
    def __init__(self, session: AsyncSession, apic: ApicClient | None = None, avi: AviClient | None = None,
                 grafana: GrafanaClient | None = None):
        self.session = session
        self.apic = apic or ApicClient.from_settings()
        self.avi = avi or AviClient.from_settings()
        self.grafana = grafana or GrafanaClient.from_settings()
        self.llm = get_llm()
        self.trace: list[dict] = []
        self.evidence: list[Evidence] = []

    async def _step(self, step: str, detail: str, **data: Any) -> dict:
        ev = {"type": "trace", "step": step, "detail": detail, "t": round(time.time(), 3), **data}
        self.trace.append(ev)
        await get_bus().publish("brain.trace", ev)
        return ev

    def _add(self, kind: str, title: str, body: str, **source: Any) -> Evidence:
        prefix = {"doc": "S", "live": "L", "challenge": "C"}[kind]
        n = sum(1 for e in self.evidence if e.kind == kind) + 1
        e = Evidence(f"{prefix}{n}", kind, title, body, source)
        self.evidence.append(e)
        return e

    # ---------------------------------------------------------------- 1 -- #
    async def plan(self, question: str) -> Plan:
        lang = detect_language(question)
        entities = extract_entities(question)
        premises: list[str] = []
        try:
            raw = await self.llm.complete([
                ChatMessage("system", "Extract from the network-engineering question: the factual premises the "
                            "asker assumes (list of short strings) and object names. Reply JSON: "
                            '{"premises": [...], "entities": {"epg": [], "bd": [], "contract": [], "vs": [], '
                            '"pool": [], "ip": [], "node": []}}'),
                ChatMessage("user", question)], json_mode=True)
            parsed = json.loads(raw)
            premises = [str(p) for p in parsed.get("premises", [])][:8]
            for k, vals in (parsed.get("entities") or {}).items():
                if isinstance(vals, list) and vals:
                    entities[k] = sorted(set(entities.get(k, [])) | {str(v) for v in vals})
        except Exception as exc:
            log.debug("plan LLM step failed, regex only: %s", exc)
        return Plan(premises, entities, bool(CHANGE_WORDS.search(question)), "Hebrew" if lang == "he" else "English")

    # ---------------------------------------------------------------- 2 -- #
    async def retrieve(self, question: str, plan: Plan) -> None:
        q = question + " " + " ".join(v for vals in plan.entities.values() for v in vals)
        for h in await search(self.session, q, k=6):
            if h.score < 0.05:
                continue
            loc = ", ".join(f"{k} {v}" for k, v in h.meta.items() if k in ("heading", "slide", "page", "table"))
            self._add("doc", f"{h.title}{' (' + loc + ')' if loc else ''}", h.text[:1500],
                      path=h.path, chunk_id=h.chunk_id, score=round(h.score, 3))

    # ---------------------------------------------------------------- 3 -- #
    async def observe(self, plan: Plan, question: str = "") -> None:
        ents = plan.entities
        try:
            if FABRIC_WORDS.search(question) or "node" in ents:
                nodes = await self.apic.fabric_nodes()
                by_pod: dict[str, list[dict]] = {}
                for n in nodes:
                    by_pod.setdefault(n["pod"], []).append(n)
                lines = []
                for pod, ns in sorted(by_pod.items()):
                    roles = {r: sum(1 for n in ns if n["role"] == r) for r in ("controller", "spine", "leaf")}
                    lines.append(f"pod-{pod}: {roles['controller']} APIC, {roles['spine']} spines, "
                                 f"{roles['leaf']} leaves")
                    for n in ns:
                        lines.append(f"  node-{n['id']} {n['name']} {n['role']} {n['model']} {n['version']} "
                                     f"state={n['fabricSt']}")
                self._add("live", "APIC fabric inventory (pods, nodes, versions)", "\n".join(lines), system="apic")
            if any(k in ents for k in ("epg", "contract", "bd", "tenant")):
                contracts = await self.apic.contracts()
                wanted_epg = {e.lower() for e in ents.get("epg", [])}
                wanted_c = {c.lower() for c in ents.get("contract", [])}
                for c in contracts:
                    epgs = {x.rsplit("epg-", 1)[-1].lower() for x in c.providers + c.consumers}
                    if c.name.lower() in wanted_c or epgs & wanted_epg:
                        self._add("live", f"APIC contract {c.name}",
                                  f"filters={c.filters} providers={c.providers} consumers={c.consumers}",
                                  system="apic", dn=c.dn)
                if "bd" in ents:
                    wanted = {b.lower() for b in ents["bd"]}
                    for b in await self.apic.bridge_domains():
                        if b["name"].lower() in wanted:
                            self._add("live", f"APIC BD {b['name']}", json.dumps(b), system="apic", dn=b["dn"])
            if "ip" in ents:
                for ip in ents["ip"][:5]:
                    eps = await self.apic.find_endpoint(ip)
                    self._add("live", f"APIC endpoint lookup {ip}",
                              json.dumps(eps) if eps else "not learned in the fabric", system="apic")
            if any(k in ents for k in ("node", "epg", "bd")) or not ents:
                faults = await self.apic.faults()
                keys = [v.lower() for k in ("node", "epg", "bd") for v in ents.get(k, [])]
                nodes = {re.sub(r"\D", "", n) for n in ents.get("node", [])}
                rel = [f for f in faults if not keys or any(k in f.dn.lower() for k in keys)
                       or any(f"node-{n}/" in f.dn for n in nodes if n)]
                if rel:
                    self._add("live", "APIC active critical/major faults",
                              "\n".join(f"{f.severity} {f.code} {f.dn}: {f.descr}" for f in rel[:10]), system="apic")
            if "vs" in ents or "pool" in ents:
                pools = await self.avi.pools()
                pool_by_ref = {f"/api/pool/{p.uuid}": p for p in pools}
                for vs in await self.avi.virtual_services():
                    if vs.name.lower() in {v.lower() for v in ents.get("vs", [])}:
                        p = pool_by_ref.get(vs.pool_ref)
                        self._add("live", f"Avi VS {vs.name}",
                                  f"state={vs.oper_state} health={vs.health} vip={vs.vip} reasons={vs.reasons} "
                                  f"pool={p.name if p else '?'} members={p.members if p else '?'} "
                                  f"up={p.servers_up if p else '?'}", system="avi", uuid=vs.uuid)
                for p in pools:
                    if p.name.lower() in {v.lower() for v in ents.get("pool", [])}:
                        self._add("live", f"Avi pool {p.name}",
                                  f"members={p.members} enabled={p.members_enabled} up={p.servers_up} "
                                  f"state={p.oper_state}", system="avi", uuid=p.uuid)
            if "node" in ents:
                alerts = await self.grafana.active_alerts()
                rel = [a for a in alerts if any(n.lower() in json.dumps(a.labels).lower() for n in ents["node"])]
                if rel:
                    self._add("live", "Grafana active alerts",
                              "\n".join(f"{a.severity} {a.name}: {a.summary}" for a in rel), system="grafana")
        except Exception as exc:
            self._add("live", "Live check failed", f"{type(exc).__name__}: {exc}", system="error")

    # ---------------------------------------------------------------- 4 -- #
    def challenge(self, question: str, plan: Plan) -> None:
        if plan.is_change and not ROLLBACK_WORDS.search(question):
            self._add("challenge", "No rollback stated",
                      "The request describes a change but states no rollback step. A change plan is incomplete "
                      "without one (DC Standards §2 requires a documented rollback for contract changes).")
        if plan.is_change and ROUTING_WORDS.search(question):
            self._add("challenge", "Asymmetric routing risk",
                      "Routing/L3Out/border change: confirm return traffic uses the same border-leaf pair and "
                      "that no stateful device (firewall, Avi SE) sees only one direction.")
        for e in self.evidence:
            if e.kind != "live":
                continue
            if e.title.startswith("APIC contract") and ("providers=[]" in e.body or "consumers=[]" in e.body):
                self._add("challenge", f"Contract mismatch in {e.title}",
                          "Contract has no provider or no consumer: traffic will not be permitted as assumed.")
            if e.title.startswith("APIC contract") and "'default'" in e.body:
                self._add("challenge", f"Permit-any filter in {e.title}",
                          "Uses the 'default' filter. Any 'is X blocked?' premise is likely false.")
            if e.title.startswith(("Avi pool", "Avi VS")):
                m = re.search(r"members=\[([^\]]*)\]", e.body)
                if m is not None and len([x for x in m.group(1).split(",") if x.strip()]) < 2:
                    self._add("challenge", f"No redundancy: {e.title}",
                              "Single-member pool: any maintenance on that server is an outage.")
        inv = next((e for e in self.evidence if e.title.startswith("APIC fabric inventory")), None)
        if inv:
            inactive = [ln.strip() for ln in inv.body.splitlines() if "state=" in ln and "state=active" not in ln]
            if inactive:
                self._add("challenge", "Inactive fabric node(s)",
                          "Not every node is active: " + "; ".join(inactive) + ". Any answer that assumes full "
                          "redundancy in that pod is wrong until this is explained.")
            versions = {ln.split()[4] for ln in inv.body.splitlines()
                        if ln.strip().startswith("node-") and (" leaf " in ln or " spine " in ln)}
            if len(versions) > 1:
                self._add("challenge", "Mixed switch software",
                          f"Switches run different versions ({', '.join(sorted(versions))}). Check feature/bug "
                          "parity before assuming behaviour is identical across pods.")
        docs = " ".join(e.body.lower() for e in self.evidence if e.kind == "doc")
        for k in ("vs", "epg", "contract"):
            for name in plan.entities.get(k, []):
                if name.lower() not in docs:
                    self._add("challenge", f"Undocumented: {name}",
                              f"{name} is not mentioned in any retrieved document. Possible documentation drift.")

    # ---------------------------------------------------------------- 5 -- #
    def _evidence_block(self) -> str:
        if not self.evidence:
            return "EVIDENCE: (none found)"
        return "EVIDENCE:\n" + "\n\n".join(f"[{e.ref}] {e.title}\n{e.body}" for e in self.evidence)

    async def run(self, question: str, history: list[dict] | None = None) -> AsyncIterator[dict]:
        yield await self._step("plan", "Extracting premises and objects")
        plan = await self.plan(question)
        yield await self._step("plan", f"{len(plan.premises)} premise(s); objects: "
                               f"{', '.join(v for vs in plan.entities.values() for v in vs) or 'none'}",
                               premises=plan.premises, entities=plan.entities)
        yield await self._step("retrieve", "Searching standards, HLDs, runbooks (he+en)")
        await self.retrieve(question, plan)
        yield await self._step("retrieve", f"{sum(e.kind == 'doc' for e in self.evidence)} document passage(s)")
        yield await self._step("observe", "Read-only live checks (APIC / Avi / Grafana)")
        await self.observe(plan, question)
        yield await self._step("observe", f"{sum(e.kind == 'live' for e in self.evidence)} live fact(s)")
        self.challenge(question, plan)
        yield await self._step("challenge", f"{sum(e.kind == 'challenge' for e in self.evidence)} challenge(s) raised")
        yield {"type": "citations", "citations": [e.__dict__ for e in self.evidence]}
        msgs = [ChatMessage("system", SYSTEM_PROMPT.format(language=plan.language)),
                ChatMessage("system", self._evidence_block())]
        for h in (history or [])[-6:]:
            msgs.append(ChatMessage(h["role"], h["content"]))
        if plan.premises:
            msgs.append(ChatMessage("system", "Premises to verify: " + "; ".join(plan.premises)))
        msgs.append(ChatMessage("user", question))
        yield await self._step("answer", "Composing answer")
        try:
            async for tok in self.llm.stream(msgs):
                yield {"type": "token", "text": tok}
        except Exception as exc:  # surface it in the chat instead of dropping the stream
            log.exception("LLM call failed")
            detail = _llm_error(exc)
            yield await self._step("answer", f"LLM error: {detail}")
            yield {"type": "error", "message": detail}
            yield {"type": "token", "text": f"\n\n⚠️ **The language model call failed:** {detail}\n\n"
                   "The evidence and challenges above were still gathered (see citations)."}
        if self.llm.provider == "stub":
            # make stub mode still useful: list the deterministic challenges verbatim
            ch = [e for e in self.evidence if e.kind == "challenge"]
            if ch:
                yield {"type": "token", "text": "\n\n**Pushback & risks:**\n" +
                       "\n".join(f"- [{e.ref}] {e.title}: {e.body}" for e in ch)}
        yield {"type": "done"}


def _llm_error(exc: Exception) -> str:
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        hint = {401: "API key rejected (check MAMBA_LLM_API_KEY / OpenBao secret/mamba/llm)",
                403: "API key not allowed to use this model", 404: "model or URL not found (check MAMBA_LLM_MODEL "
                "and MAMBA_LLM_BASE_URL)", 429: "rate limited by the LLM endpoint"}.get(code, "")
        return f"HTTP {code} from {exc.request.url.host}" + (f": {hint}" if hint else "")
    if isinstance(exc, httpx.ConnectError) and "CERTIFICATE" in str(exc).upper():
        return f"TLS certificate not trusted for the LLM endpoint ({exc}). Check MAMBA_CA_BUNDLE."
    if isinstance(exc, httpx.ConnectError):
        return (f"cannot reach the LLM endpoint {get_settings().llm_base_url} ({exc}). "
                "Check MAMBA_LLM_BASE_URL, DNS and that this host can route to it.")
    if isinstance(exc, httpx.TimeoutException):
        return "timed out waiting for the LLM endpoint"
    return f"{type(exc).__name__}: {exc}"[:300]


async def close_clients(r: Reasoner) -> None:
    for c in (r.apic, r.avi, r.grafana):
        try:
            await c.aclose()
        except Exception:
            pass
