"""On-prem contract test: does the REAL environment look like what Mamba's code expects?

    docker compose exec backend python -m app.contract [--json /tmp/contract.json]

Runs every read Mamba depends on against the real APIC sites, Avi, Grafana and the AI API, with the
same read-only clients, and checks how the parsed results look. Nothing is changed anywhere.

The report is built so it can be read out or retyped from a closed network: it holds ONLY pass/fail,
object counts, timings, HTTP status codes and the NAMES of fields that came back empty. No object
names, DNs, IPs, hostnames, credentials or message text are ever printed. As a last check, the report is
matched against the site's denylist (MAMBA_DENYLIST_FILE, see app.leakcheck) and withheld if anything matches.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.config import ChatMessage, get_llm, get_settings

OK, WARN, FAIL = "PASS", "WARN", "FAIL"


@dataclass
class Row:
    system: str
    check: str
    status: str
    count: int | None = None
    ms: int = 0
    note: str = ""
    empty_fields: dict[str, int] = field(default_factory=dict)


def _as_dict(o: Any) -> dict:
    return dataclasses.asdict(o) if dataclasses.is_dataclass(o) else dict(o)


def empty_fields(items: list, keys: list[str]) -> dict[str, int]:
    """How many parsed objects have each expected field empty/unknown (field names only)."""
    out = {}
    for k in keys:
        n = sum(1 for i in items if _as_dict(i).get(k) in (None, "", [], "UNKNOWN"))
        if n:
            out[k] = n
    return out


def _safe_error(exc: BaseException) -> str:
    """Error class and HTTP status only: messages can echo hostnames or object names."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect (DNS, routing, firewall or TLS)" + (
            " - certificate not trusted" if "CERTIFICATE" in str(exc).upper() else "")
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    return type(exc).__name__


async def _run(system: str, check: str, fn, keys: list[str] | None = None, warn_if_empty: bool = False) -> Row:
    t = time.perf_counter()
    try:
        items = await fn()
        ms = int((time.perf_counter() - t) * 1000)
        n = len(items) if hasattr(items, "__len__") else None
        ef = empty_fields(list(items), keys) if keys and n else {}
        status = OK
        note = ""
        if ef and n and max(ef.values()) == n:
            status, note = WARN, "a field The Watcher needs is empty on every object (format differs from expected)"
        elif ef:
            note = "some objects have empty fields"
        if warn_if_empty and not n:
            status, note = WARN, "returned nothing (expected some objects)"
        if ms > 30_000:
            status, note = WARN, (note + "; " if note else "") + "slow (>30 s)"
        return Row(system, check, status, n, ms, note, ef)
    except Exception as exc:
        return Row(system, check, FAIL, None, int((time.perf_counter() - t) * 1000), _safe_error(exc))


async def apic_rows() -> list[Row]:
    from app.connectors.aci_apic import ApicClient, configured_sites

    rows: list[Row] = []
    for name, url in configured_sites():
        try:
            c = ApicClient.for_site(name, url)
        except Exception as exc:
            rows.append(Row(f"apic:{name}", "credentials", FAIL, note=_safe_error(exc)))
            continue
        try:
            sysname = f"apic:{name}"
            rows.append(await _run(sysname, "fabric nodes", c.fabric_nodes,
                                   ["id", "name", "role", "model", "version", "fabricSt", "pod"], True))
            rows.append(await _run(sysname, "faults (critical/major)", c.faults,
                                   ["code", "severity", "dn", "descr", "created"]))
            rows.append(await _run(sysname, "tenants", c.tenants, None, True))
            rows.append(await _run(sysname, "EPGs", c.epgs, ["name", "dn", "pcEnfPref"], True))
            rows.append(await _run(sysname, "bridge domains", c.bridge_domains,
                                   ["name", "dn", "unicastRoute", "arpFlood", "unkMacUcastAct",
                                    "limitIpLearnToSubnets"], True))
            rows.append(await _run(sysname, "contracts + providers/consumers", c.contracts,
                                   ["name", "dn", "tenant", "filters", "providers", "consumers"]))
            rows.append(await _run(sysname, "fabric health", lambda c=c: _dict_items(c.fabric_health()), None, True))
            # proactive insights count objects with rsp-subtree-include=count (one small GET per class)
            rows.append(await _run(sysname, "object counts (insights)",
                                   lambda c=c: _counts(c), None, True))
            # VMware through the VMM integration: counts only (domains, controllers, hosts, adjacencies, VMs,
            # port groups, VMM endpoints). Zero everywhere just means no VMM domain on this site.
            rows.append(await _run(sysname, "VMM / vCenter via APIC (counts)", lambda c=c: _vmm_counts(c)))
            # L3Outs, BGP peers, L4-L7 devices, service graphs, PBR destinations: counts only
            rows.append(await _run(sysname, "fabric edge (counts)",
                                   lambda c=c: _list_counts(c.edge(), ("l3extOut", "bgpPeerEntry", "vnsLDevVip",
                                                                       "vnsGraphInst", "vnsRedirectDest"))))
            # the read-only account must be allowed to read the audit log for "what changed?"
            since = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
            rows.append(await _run(sysname, "audit log (7 days)", lambda c=c, since=since: c.audit_log(since),
                                   ["created", "user", "ind", "affected"], True))
        finally:
            await c.aclose()
    return rows


async def _list_counts(coro, keys) -> list[int]:
    raw = await coro
    return [len(raw[k]) for k in keys]


async def _vmm_counts(c) -> list[int]:
    raw = await c.vmm()
    return [len(raw[k]) for k in ("vmmDomP", "compCtrlr", "compHv", "hvsAdj", "compVm", "vmmEpPD", "endpoints")]


async def _counts(c) -> list[int]:
    """EPG and endpoint counts; the row fails if the APIC doesn't answer count queries as expected."""
    epgs, eps = await c.count("fvAEPg"), await c.count("fvCEp")
    if epgs <= 0:
        raise ValueError("EPG count query returned 0")
    return [epgs, eps]


async def _dict_items(coro) -> list:
    return list((await coro).items())


async def avi_rows() -> list[Row]:
    """One block per Avi site (controller); system "avi" when there is only one."""
    from app import sites
    from app.connectors.avi_lb import AviClient

    cfgs = sites.current("avi")
    rows: list[Row] = []
    for cfg in cfgs:
        sysname = f"avi:{cfg.name}" if len(cfgs) > 1 else "avi"
        try:
            a = AviClient.for_site(cfg)
        except Exception as exc:
            rows.append(Row(sysname, "credentials", FAIL, note=_safe_error(exc)))
            continue
        try:
            rows += [
                await _run(sysname, "virtual services", a.virtual_services,
                           ["uuid", "name", "vip", "oper_state", "health", "pool_ref"], True),
                await _run(sysname, "pools", a.pools, ["uuid", "name", "members", "oper_state"], True),
                await _run(sysname, "certificates", a.certificates, ["uuid", "name", "common_name", "not_after"]),
            ]
        finally:
            await a.aclose()
    return rows


async def grafana_rows() -> list[Row]:
    from app.connectors.grafana import GrafanaClient

    try:
        g = GrafanaClient.from_settings()
    except Exception as exc:
        return [Row("grafana", "credentials", FAIL, note=_safe_error(exc))]
    try:
        return [await _run("grafana", "active alerts", g.active_alerts, None),
                await _run("grafana", "alert rules", g.alert_rules, None)]
    finally:
        await g.aclose()


async def ndo_rows() -> list[Row]:
    from app.connectors import ndo

    if not get_settings().ndo_url:
        return [Row("ndo", "configured", OK, note="MAMBA_NDO_URL not set: NDO not used, nothing to test")]
    try:
        n = ndo.NdoClient.from_settings()
    except Exception as exc:
        return [Row("ndo", "credentials", FAIL, note=_safe_error(exc))]
    try:
        return [await _run("ndo", "sites", lambda: _dict_items(n.sites()), None, True),
                await _run("ndo", "tenants", lambda: _dict_items(n.tenants()), None, True),
                await _run("ndo", "schemas (full)", n.schemas, ["id", "templates"], True),
                await _run("ndo", "template objects", lambda: _objs(n), ["kind", "name", "tenant"], True)]
    finally:
        await n.aclose()


async def rest_rows() -> list[Row]:
    """Config-only integrations: one row per endpoint (counts and timings only, like every other row)."""
    from app import integrations
    from app.integrations import rest

    specs, errors = integrations.rest_specs()
    rows = [Row("integrations", "config file", FAIL, note=e.split(":")[0] + ": invalid (see /api/integrations)")
            for e in errors]
    for spec in specs:
        if spec.name in integrations.disabled():
            continue
        try:
            c = rest.client_for(spec)
        except Exception as exc:
            rows.append(Row(f"x_{spec.name}", "credentials", FAIL, note=_safe_error(exc)))
            continue
        try:
            for ep in spec.endpoints:
                if any(p.required and p.name not in ep.contract_params for p in ep.params):
                    rows.append(Row(f"x_{spec.name}", ep.name, OK, note="needs a parameter: set contract_params "
                                    "to test it"))
                    continue

                async def call(ep=ep, c=c) -> list[dict]:
                    _, rows_ = await rest.query(c, ep, ep.contract_params)
                    return rows_

                rows.append(await _run(f"x_{spec.name}", ep.name, call, ep.fields or None))
        finally:
            await c.aclose()
    return rows


async def mcp_rows() -> list[Row]:
    """External MCP servers and skills: whether each loads, and how many tools/skills (names of tools only)."""
    from app import skills
    from app.integrations import mcp_servers

    specs, errors = mcp_servers.specs()
    rows = [Row("mcp", "config file", FAIL, note=e.split(":")[0] + ": invalid (see /api/integrations)")
            for e in errors]
    for spec in mcp_servers.enabled_specs():
        t = time.perf_counter()
        _, st = await mcp_servers.discover_one(spec)
        ms = int((time.perf_counter() - t) * 1000)
        if st["status"] != "ok":
            rows.append(Row(spec.integration, "connect + list tools", FAIL, ms=ms, note=st["error"][:200]))
            continue
        note = f"{st['offered']} offered"
        if st["refused"]:
            note += "; refused: " + ", ".join(f"{r['tool']} ({r['reason']})" for r in st["refused"])
        if st["missing"]:
            note += "; allowed but not offered: " + ", ".join(st["missing"])
        rows.append(Row(spec.integration, "connect + list tools", OK if st["allowed"] else WARN, len(st["allowed"]),
                        ms, note))
    loaded, skill_errors = skills.load()
    if loaded or skill_errors:
        rows.append(Row("skills", "loaded", WARN if skill_errors else OK, len(loaded),
                        note=f"{len(skill_errors)} skill(s) failed to load (see /api/skills)" if skill_errors else ""))
    return rows


async def _objs(n) -> list[dict]:
    return [o.__dict__ for o in await n.objects()]


async def llm_rows() -> list[Row]:
    llm = get_llm()
    rows = []
    if llm.provider == "stub":
        return [Row("ai-api", "provider", WARN, note="MAMBA_LLM_PROVIDER=stub")]
    t = time.perf_counter()
    try:
        h = await llm.health()
        ok = h.get("ok")
        rows.append(Row("ai-api", "model list", OK if ok else FAIL, len(h.get("models", [])),
                        int((time.perf_counter() - t) * 1000),
                        "" if ok else "configured MAMBA_LLM_MODEL is not served (model names are in the "
                                      "self-check output on this host)"))
    except Exception as exc:
        rows.append(Row("ai-api", "model list", FAIL, note=_safe_error(exc)))
        return rows
    fast = get_llm("fast")
    if fast.model != llm.model:
        served = fast.model in h.get("models", [])
        rows.append(Row("ai-api", "fast model served", OK if served else FAIL,
                        note="" if served else "MAMBA_LLM_FAST_MODEL is not served by the AI API"))
    msgs = [ChatMessage("system", "Answer in one short sentence."),
            ChatMessage("user", "What does a leaf switch do in Cisco ACI? Answer in Hebrew.")]
    t = time.perf_counter()
    first = None
    n = 0
    try:
        async for kind, _ in llm.stream_events(msgs, max_tokens=200):
            if first is None:
                first = time.perf_counter() - t
            if kind == "content":
                n += 1
        total = time.perf_counter() - t
        status = OK if total < 60 else WARN
        rows.append(Row("ai-api", "streamed answer", status, n, int(total * 1000),
                        f"first data after {first or 0:.1f}s; reasoning_effort "
                        f"{'accepted' if llm._effort_supported else 'not supported (dropped)'}"))
    except Exception as exc:
        rows.append(Row("ai-api", "streamed answer", FAIL, note=_safe_error(exc)))
    rows.append(await tool_calling_row(llm))
    return rows


async def tool_calling_row(llm) -> Row:
    """Can the model call tools? The Watcher's agent mode needs it; without it, it falls back to guided checks."""
    from app.config import ToolsUnsupported
    from app.engine.reasoning import active_tools

    TOOLS = active_tools()  # noqa: N806

    msgs = [ChatMessage("system", "You are a network assistant. Use the tools to answer; never guess."),
            ChatMessage("user", "Are any Avi virtual services down right now?")]
    t = time.perf_counter()
    names: list[str] = []
    try:
        async for kind, val in llm.stream_chat(msgs, TOOLS, max_tokens=400):
            if kind == "tool_calls":
                names = [c["name"] for c in val]
    except ToolsUnsupported:
        return Row("ai-api", "tool calling", FAIL, ms=int((time.perf_counter() - t) * 1000),
                   note="endpoint rejects `tools`: The Watcher falls back to guided checks. Enable the tool-call "
                        "parser on the AI API, or set MAMBA_LLM_TOOLS=off")
    except Exception as exc:
        return Row("ai-api", "tool calling", FAIL, note=_safe_error(exc))
    ms = int((time.perf_counter() - t) * 1000)
    known = {x["function"]["name"] for x in TOOLS}
    if not names:
        return Row("ai-api", "tool calling", WARN, 0, ms, "model answered without calling a tool: if this repeats, "
                   "the server may lack a tool-call parser for this model (answers would not be checked live)")
    bad = [n for n in names if n not in known]
    return Row("ai-api", "tool calling", OK if not bad else WARN, len(names), ms,
               "called: " + ", ".join(names) + (f"; unknown tool names: {len(bad)}" if bad else ""))


async def run() -> list[Row]:
    try:  # the Sites page's sites, not .env (the page is the source of truth after the first start)
        from app import sites

        await sites.refresh()
    except Exception as exc:
        print(f"sites table not readable ({exc}); using the sites in .env", file=sys.stderr)
    if get_settings().demo_mode:
        print("demo mode: nothing real to test (set MAMBA_DEMO_MODE=false)", file=sys.stderr)
    rows = []
    for part in (apic_rows, avi_rows, grafana_rows, ndo_rows, rest_rows, mcp_rows, llm_rows):
        rows += await part()
    return rows


def render(rows: list[Row]) -> str:
    lines = ["Mamba Brain contract test (counts, timings and field names only)", ""]
    for r in rows:
        cnt = "" if r.count is None else f"{r.count:>7}"
        ef = (" empty: " + ", ".join(f"{k}={v}" for k, v in r.empty_fields.items())) if r.empty_fields else ""
        lines.append(f"  {r.status:<4} {r.system:<14} {r.check:<32} {cnt:>7} {r.ms:>7} ms  {r.note}{ef}")
    fails = sum(r.status == FAIL for r in rows)
    warns = sum(r.status == WARN for r in rows)
    lines += ["", f"{len(rows) - fails - warns} pass, {warns} warn, {fails} fail"]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", help="also write the report as JSON here")
    args = ap.parse_args()
    rows = asyncio.run(run())
    report, data = render(rows), json.dumps([dataclasses.asdict(r) for r in rows], indent=2)
    # Last line of defence: the report is meant to be carried out of the closed network, so it is checked
    # against the site's denylist (MAMBA_DENYLIST_FILE) and for secrets before anything is printed or saved.
    from app.leakcheck import load_denylist, scan_text

    hits = scan_text(report + "\n" + data, load_denylist(), "contract report")
    if hits:
        print("Contract report WITHHELD: it matches " + ", ".join(sorted({h.rule for h in hits}))
              + ". Nothing was printed or saved. Fix the note that carries it, or the denylist entry.", file=sys.stderr)
        return 3
    print(report)
    if args.json:
        with open(args.json, "w") as f:
            f.write(data)
    return 1 if any(r.status == FAIL for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
