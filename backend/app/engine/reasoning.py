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

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import ChatMessage, get_llm, get_settings
from app.connectors.aci_apic import ApicClient, ApicFabric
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
# Greetings and thanks: answer at once, no planning call, no document search, no live reads.
SMALL_TALK = re.compile(
    r"^\W*(hi|hello|hey|yo|thanks|thank you|thx|ok|okay|cool|good (morning|evening|night)|bye|"
    r"how are you|what'?s up|who are you|what can you do|"
    r"שלום|היי|הי|תודה|תודה רבה|בוקר טוב|ערב טוב|לילה טוב|מה נשמע|מה קורה|מה שלומך|מי אתה|ביי|סבבה|אחלה)"
    r"[\W\s]*(mamba|ממבה)?[\W\s]*$", re.I)

SMALL_TALK_PROMPT = """You are Mamba, a read-only AI teammate for the data-center network team (Cisco ACI,
VMware Avi, Grafana alerts). The user sent small talk. Reply in {language}, in one or two short friendly
sentences, and offer something concrete you can check (alerts, ACI sites and fabric, Avi virtual services,
standards and runbooks). Do not invent any network state."""

CHANGE_WORDS = re.compile(
    r"\b(add|remove|delete|change|modify|migrate|move|replace|deploy|disable|enable|shut)\b|"
    r"(להוסיף|להסיר|למחוק|לשנות|להעביר|לכבות|להפעיל|שינוי|מיגרציה)", re.I)
ROLLBACK_WORDS = re.compile(r"rollback|roll back|revert|back[- ]?out|חזרה|רולבק|שחזור", re.I)
FABRIC_WORDS = re.compile(
    r"\b(fabric|pods?|sites?|nodes?|switch(es)?|leaf|leaves|leafs|spines?|inventory|firmware|version|upgrade|"
    r"apic|controller|multi-?pod|multi-?site|dr)\b|(אתר|אתרים|פוד|מתג|מתגים|גרסה|שדרוג|קונטרולר)", re.I)
# "what EPGs / tenants / BDs do we have": list the logical policy per site
POLICY_WORDS = re.compile(
    r"\b(epgs?|end ?point groups?|tenants?|bds?|bridge[- ]domains?|vrfs?|app(lication)?[- ]profiles?|aps)\b|"
    r"(טננט|טננטים|אפליקציה פרופייל)", re.I)
INVENTORY_MAX_EPGS = 300  # per site; beyond that list counts per tenant to keep the prompt small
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
    def __init__(self, session: AsyncSession, apic: ApicClient | ApicFabric | None = None, avi: AviClient | None = None,
                 grafana: GrafanaClient | None = None):
        self.session = session
        self.apic = ApicFabric.wrap(apic)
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
            raw = await asyncio.wait_for(self.llm.complete([
                ChatMessage("system", "Extract from the network-engineering question: the factual premises the "
                            "asker assumes (list of short strings) and object names. Reply JSON: "
                            '{"premises": [...], "entities": {"epg": [], "bd": [], "contract": [], "vs": [], '
                            '"pool": [], "ip": [], "node": []}}'),
                ChatMessage("user", question)], json_mode=True, max_tokens=512),
                get_settings().llm_plan_timeout_s)
            parsed = json.loads(raw)
            premises = [str(p) for p in parsed.get("premises", [])][:8]
            for k, vals in (parsed.get("entities") or {}).items():
                if isinstance(vals, list) and vals:
                    entities[k] = sorted(set(entities.get(k, [])) | {str(v) for v in vals})
        except TimeoutError:
            log.info("plan LLM step took over %ss, using regex extraction only", get_settings().llm_plan_timeout_s)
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

    async def _policy_inventory(self, tenants: list[str]) -> None:
        """Tenants, application profiles, EPGs and BDs per site, compact enough for the prompt."""
        want = {t.lower() for t in tenants}
        epgs, bds = await self.apic.epgs(), await self.apic.bridge_domains()

        def tenant_ap(dn: str) -> tuple[str, str]:
            parts = dn.split("/")
            tn = next((x[3:] for x in parts if x.startswith("tn-")), "?")
            ap = next((x[3:] for x in parts if x.startswith("ap-")), "")
            return tn, ap

        sites = sorted({e.get("site", "") for e in epgs} | {b.get("site", "") for b in bds})
        for site in sites:
            tree: dict[str, dict[str, list[str]]] = {}
            n = 0
            for e in epgs:
                if e.get("site", "") != site:
                    continue
                tn, ap = tenant_ap(e.get("dn", ""))
                if want and tn.lower() not in want:
                    continue
                enf = " (isolated)" if e.get("pcEnfPref") == "enforced" else ""
                tree.setdefault(tn, {}).setdefault(ap, []).append(e.get("name", "") + enf)
                n += 1
            site_bds: dict[str, list[str]] = {}
            for b in bds:
                if b.get("site", "") == site:
                    tn, _ = tenant_ap(b.get("dn", ""))
                    if not want or tn.lower() in want:
                        site_bds.setdefault(tn, []).append(b.get("name", ""))
            lines = [f"site {site}" if site else "fabric"]
            lines[0] += f": {len(tree)} tenant(s) with EPGs, {n} EPG(s), {sum(map(len, site_bds.values()))} BD(s)"
            for tn in sorted(set(tree) | set(site_bds)):
                aps = tree.get(tn, {})
                lines.append(f"tenant {tn}: {sum(map(len, aps.values()))} EPG(s), {len(site_bds.get(tn, []))} BD(s)")
                if n <= INVENTORY_MAX_EPGS:
                    for ap, names in sorted(aps.items()):
                        lines.append(f"  ap {ap or '-'}: {', '.join(sorted(names))}")
                    if site_bds.get(tn):
                        lines.append(f"  BDs: {', '.join(sorted(site_bds[tn]))}")
            if n > INVENTORY_MAX_EPGS:
                lines.append(f"(names omitted: {n} EPGs. Ask about one tenant to list them.)")
            title = "APIC tenants, EPGs and BDs" + (f" - site {site}" if site else "")
            self._add("live", title, "\n".join(lines), system="apic", site=site)

    # ---------------------------------------------------------------- 3 -- #
    async def observe(self, plan: Plan, question: str = "") -> None:
        ents = plan.entities
        try:
            if FABRIC_WORDS.search(question) or "node" in ents:
                nodes = await self.apic.fabric_nodes()
                by_site: dict[str, dict[str, list[dict]]] = {}
                for n in nodes:
                    by_site.setdefault(n.get("site", ""), {}).setdefault(n["pod"], []).append(n)
                for site, pods in sorted(by_site.items()):
                    lines = [f"site {site} (own APIC cluster)"] if site else []
                    for pod, ns in sorted(pods.items()):
                        roles = {r: sum(1 for n in ns if n["role"] == r) for r in ("controller", "spine", "leaf")}
                        lines.append(f"pod-{pod}: {roles['controller']} APIC, {roles['spine']} spines, "
                                     f"{roles['leaf']} leaves")
                        for n in ns:
                            lines.append(f"  node-{n['id']} {n['name']} {n['role']} {n['model']} {n['version']} "
                                         f"state={n['fabricSt']}")
                    title = "APIC fabric inventory" + (f" - site {site}" if site else "") + " (pods, nodes, versions)"
                    self._add("live", title, "\n".join(lines), system="apic", site=site)
            if POLICY_WORDS.search(question) or "tenant" in ents:
                await self._policy_inventory(ents.get("tenant", []))
            if any(k in ents for k in ("epg", "contract", "bd", "tenant")):
                contracts = await self.apic.contracts()
                wanted_epg = {e.lower() for e in ents.get("epg", [])}
                wanted_c = {c.lower() for c in ents.get("contract", [])}
                for c in contracts:
                    epgs = {x.rsplit("epg-", 1)[-1].lower() for x in c.providers + c.consumers}
                    if c.name.lower() in wanted_c or epgs & wanted_epg:
                        self._add("live", f"APIC contract {c.name}{' @' + c.site if c.site else ''}",
                                  f"filters={c.filters} providers={c.providers} consumers={c.consumers}",
                                  system="apic", dn=c.dn)
                if "bd" in ents:
                    wanted = {b.lower() for b in ents["bd"]}
                    for b in await self.apic.bridge_domains():
                        if b["name"].lower() in wanted:
                            self._add("live", f"APIC BD {b['name']}{' @' + b['site'] if b.get('site') else ''}",
                                      json.dumps(b), system="apic", dn=b["dn"])
            if "ip" in ents:
                for ip in ents["ip"][:5]:
                    eps = await self.apic.find_endpoint(ip)
                    where = f" (searched sites: {', '.join(self.apic.sites)})" if self.apic.multi else ""
                    self._add("live", f"APIC endpoint lookup {ip}",
                              (json.dumps(eps) if eps else "not learned in the fabric") + where, system="apic")
            if any(k in ents for k in ("node", "epg", "bd")) or not ents:
                faults = await self.apic.faults()
                keys = [v.lower() for k in ("node", "epg", "bd") for v in ents.get(k, [])]
                nodes = {re.sub(r"\D", "", n) for n in ents.get("node", [])}
                rel = [f for f in faults if not keys or any(k in f.dn.lower() for k in keys)
                       or any(f"node-{n}/" in f.dn for n in nodes if n)]
                if rel:
                    self._add("live", "APIC active critical/major faults",
                              "\n".join(f"{'[' + f.site + '] ' if f.site else ''}{f.severity} {f.code} {f.dn}: "
                                        f"{f.descr}" for f in rel[:10]), system="apic")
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
        site_release: dict[str, str] = {}
        for inv in (e for e in self.evidence if e.title.startswith("APIC fabric inventory")):
            site = inv.source.get("site", "")
            where = f" at site {site}" if site else ""
            inactive = [ln.strip() for ln in inv.body.splitlines() if "state=" in ln and "state=active" not in ln]
            if inactive:
                self._add("challenge", f"Inactive fabric node(s){where}",
                          "Not every node is active: " + "; ".join(inactive) + ". Any answer that assumes full "
                          "redundancy in that pod is wrong until this is explained.")
            versions = sorted({ln.split()[4] for ln in inv.body.splitlines()
                               if ln.strip().startswith("node-") and (" leaf " in ln or " spine " in ln)})
            if len(versions) > 1:
                self._add("challenge", f"Mixed switch software{where}",
                          f"Switches run different versions ({', '.join(versions)}). Check feature/bug "
                          "parity before assuming behaviour is identical across pods.")
            if site:
                site_release[site] = "/".join(versions)
        if len(set(site_release.values())) > 1:
            self._add("challenge", "ACI sites run different releases",
                      "; ".join(f"{k}: {v}" for k, v in sorted(site_release.items())) + ". Do not assume a "
                      "feature, bug or behaviour seen on one site applies to the other.")
        for site, err in self.apic.errors.items():
            self._add("challenge", f"Site {site} not checked",
                      f"Live reads from APIC site {site} failed ({err}). Anything said about {site} is unverified.")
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
        # keep the prompt bounded: long prompts are what make a shared endpoint slow to answer
        return "EVIDENCE:\n" + "\n\n".join(
            f"[{e.ref}] {e.title}\n{e.body if len(e.body) <= 4000 else e.body[:4000] + ' …(truncated)'}"
            for e in self.evidence)

    async def _answer(self, msgs: list[ChatMessage], max_tokens: int | None = None) -> AsyncIterator[dict]:
        """Stream the answer. While the model is queued or thinking, send a progress trace every few
        seconds so the UI shows it is alive (and proxies never see an idle connection)."""
        q: asyncio.Queue = asyncio.Queue()

        async def pump():
            try:
                async for item in self.llm.stream_events(msgs, max_tokens):
                    await q.put(item)
                await q.put(("end", None))
            except Exception as exc:
                await q.put(("error", exc))

        task = asyncio.create_task(pump())
        t0, started, thinking = time.monotonic(), False, False
        try:
            while True:
                try:
                    kind, val = await asyncio.wait_for(q.get(), timeout=8)
                except TimeoutError:
                    if not started:
                        what = "thinking" if thinking else "waiting for the model"
                        yield await self._step("answer", f"Still {what}… {int(time.monotonic() - t0)}s")
                    continue
                if kind == "end":
                    return
                if kind == "error":
                    raise val
                if kind == "thinking":
                    if not thinking and not started:
                        thinking = True
                        yield await self._step("answer", f"Model is reasoning ({int(time.monotonic() - t0)}s)")
                    continue
                if not started:
                    started = True
                    yield await self._step("answer", f"First words after {time.monotonic() - t0:.1f}s")
                yield {"type": "token", "text": val}
        finally:
            task.cancel()

    async def run(self, question: str, history: list[dict] | None = None) -> AsyncIterator[dict]:
        if SMALL_TALK.match(question.strip()) and len(question) < 60:
            lang = "Hebrew" if detect_language(question) == "he" else "English"
            yield await self._step("plan", "Small talk: no checks needed")
            yield {"type": "citations", "citations": []}
            msgs = [ChatMessage("system", SMALL_TALK_PROMPT.format(language=lang))]
            msgs += [ChatMessage(h["role"], h["content"]) for h in (history or [])[-4:]]
            msgs.append(ChatMessage("user", question))
            try:
                async for ev in self._answer(msgs, max_tokens=300):
                    yield ev
            except Exception as exc:
                log.exception("LLM call failed")
                detail = _llm_error(exc)
                yield {"type": "error", "message": detail}
                yield {"type": "token", "text": f"⚠️ **The language model call failed:** {detail}"}
            yield {"type": "done"}
            return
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
            async for ev in self._answer(msgs):
                yield ev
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
        return (f"the LLM endpoint sent nothing for {get_settings().llm_timeout_s:.0f}s (queued or overloaded). "
                "Raise MAMBA_LLM_TIMEOUT_S, or lower MAMBA_LLM_REASONING_EFFORT")
    return f"{type(exc).__name__}: {exc}"[:300]


async def close_clients(r: Reasoner) -> None:
    for c in (r.apic, r.avi, r.grafana):
        try:
            await c.aclose()
        except Exception:
            pass
