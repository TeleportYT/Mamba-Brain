"""Production-sized fabric: 10k EPGs, 3k BDs, 2k contracts, 5k faults, 400 leaves.

Proves the APIC client pages (never one giant response), and that chat, triage and the nightly audit
stay fast and bounded on a real-sized fabric."""

import json
import time

from app.connectors import fixtures
from app.connectors.aci_apic import ApicClient, ApicFabric
from app.connectors.readonly import ReadOnlyClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine import nightly_audit as na
from app.engine.reasoning import Reasoner, close_clients


def large_fabric_client(seen: list):
    def handler(request):
        seen.append(request)
        return fixtures.apic_large_handler(request)
    return ApicFabric([ApicClient(ReadOnlyClient("apic", "https://apic-big", transport=fixtures.mock(handler)), "BIG")])


async def test_class_queries_are_paged():
    seen: list = []
    fab = large_fabric_client(seen)
    epgs = await fab.epgs()
    assert len(epgs) == 10_000
    pages = [r for r in seen if r.url.path.endswith("/fvAEPg.json")]
    assert len(pages) == 10  # 1000 per page
    assert all(r.url.params["page-size"] == "1000" and r.url.params["order-by"] == "fvAEPg.dn" for r in pages)
    biggest = max(len(fixtures.apic_large_handler(r).content) for r in pages[:1])
    assert biggest < 1_000_000  # each page stays small


async def test_chat_on_large_fabric_is_fast_and_prompt_bounded():
    fab = large_fabric_client([])
    async with session_scope() as s:
        r = Reasoner(s, apic=fab)
        t = time.perf_counter()
        events = [ev async for ev in r.run("What EPGs do we have and are all leaves healthy?")]
        took = time.perf_counter() - t
        await close_clients(r)
    cites = next(e for e in events if e["type"] == "citations")["citations"]
    inv = next(c for c in cites if c["title"].startswith("APIC tenants, EPGs and BDs"))
    assert "10000 EPG(s)" in inv["body"] and "names omitted" in inv["body"]
    assert len(r._evidence_block()) < 40_000  # stays a reasonable prompt even with 10k EPGs
    assert took < 15, f"chat evidence took {took:.1f}s"


async def test_triage_and_audit_on_large_fabric():
    fab = large_fabric_client([])
    t = time.perf_counter()
    obs = await triage.collect_aci(fab)
    assert len(obs) == 3_400  # critical + major only, filtered on the APIC (1,600 minor never sent)
    async with session_scope() as s:
        from app.models import AlertSource

        stats = await triage.ingest(s, AlertSource.aci, obs)
        assert stats["new"] == len({o.fingerprint for o in obs}) > 3_000
        stats = await triage.ingest(s, AlertSource.aci, obs)  # second poll: nothing new, all verified
        assert stats["new"] == 0
        snap = await na.take_snapshot(fab, __import__("app.connectors.avi_lb", fromlist=["AviClient"]).AviClient
                                      .from_settings())
        findings = na.check_fabric(snap) + na.check_contracts(snap) + na.check_bd_standards(snap)
        findings += await na.check_missing_docs(s, snap)
    took = time.perf_counter() - t
    titles = [f.title for f in findings]
    assert any("is inactive" in x for x in titles) and any("standard is" in x for x in titles)
    assert sum(f.category == "missing_docs" for f in findings) <= 201
    assert len(json.dumps(snap, default=str)) < 20_000_000
    assert took < 60, f"triage + audit took {took:.1f}s"


async def test_agent_prompt_stays_bounded_on_large_fabric(monkeypatch):
    """A model that asks for everything, every round, on a 10k-EPG / 5k-fault fabric, with a long chat
    history: every request it sees stays inside the configured budgets, and it is made to answer."""
    import respx

    from app.config import LLMClient, get_settings
    from app.engine.reasoning import TOOLS
    from tests.test_agent import URL, Script, calls, sse, text

    s = get_settings()
    monkeypatch.setattr(s, "llm_context_chars", 30_000)
    monkeypatch.setattr(s, "llm_history_chars", 4_000)
    everything = calls(*[(t["function"]["name"], {"include_minor": True, "hours": 168})
                         for t in TOOLS if t["function"]["name"] != "aci_find_endpoint"])
    import httpx

    def reply(body):  # keeps asking for everything while it may; answers once tools are withheld
        return httpx.Response(200, content=sse(everything) if "tools" in body else sse(text("Here is what I found.")))

    script = Script(*[reply] * (s.llm_tool_rounds + 1))
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} " + "x" * 10_000}
               for i in range(20)]

    with respx.mock:
        respx.post(URL).mock(side_effect=script)
        async with session_scope() as db:
            r = Reasoner(db, apic=large_fabric_client([]))
            r.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")
            events = [ev async for ev in r.run("Tell me absolutely everything about the fabric", history)]
            await close_clients(r)

    assert "Here is what I found." in "".join(e["text"] for e in events if e["type"] == "token"), (
        [e for e in events if e["type"] in ("error", "trace")][-6:], len(script.bodies))
    sizes = []
    for body in script.bodies:
        by_role: dict[str, int] = {}
        for m in body["messages"]:
            by_role[m["role"]] = by_role.get(m["role"], 0) + len(m.get("content") or "")
        sizes.append(by_role)
    hist = sum(len(m.get("content") or "") for m in script.bodies[0]["messages"][1:-1])
    assert hist <= 4_000 + 200, hist  # 20 turns of 10k chars -> newest few, shortened
    assert max(x.get("tool", 0) for x in sizes) <= 30_000, sizes
    total = max(sum(x.values()) for x in sizes)
    assert total < 30_000 + 4_000 + 12_000, total  # + system prompt, question and the model's own turns
    # the budget ran out before the round limit, so the model was told to answer without tools
    assert len(script.bodies) < s.llm_tool_rounds + 1 and "tools" not in script.bodies[-1]
    assert r.context_used <= 30_000


def many_large_sites(n: int, log: list, inflight: dict, peak: dict):
    """n production-sized APIC clusters, each answering slowly enough for concurrency to show."""
    import asyncio

    import httpx

    clients = []
    for i in range(1, n + 1):
        site = f"DC{i}"
        handler = fixtures.apic_large_handler_for(site)

        async def h(request, site=site, handler=handler):
            inflight[site] = inflight.get(site, 0) + 1
            peak[site] = max(peak.get(site, 0), inflight[site])
            await asyncio.sleep(0.002)
            log.append((site, request.url.path.rsplit("/", 1)[-1], request.url.params.get("page", "0"),
                        request.url.params.get("query-target-filter", "")))
            inflight[site] -= 1
            return handler(request)

        rc = ReadOnlyClient("apic", f"https://apic-{site.lower()}.corp", transport=httpx.MockTransport(h))
        clients.append(ApicClient(rc, site))
    return ApicFabric(clients)


async def test_many_large_sites_bounded_load_and_prompt(monkeypatch):
    """8 sites x (10k EPGs, 3k BDs, 5k faults, 20k endpoints, 400 leaves). One answer that asks for
    everything: each APIC class is read once per site, in pages, with at most MAMBA_APIC_MAX_CONCURRENT
    requests in flight per APIC; the prompt stays inside its budget; and a second answer within the cache
    window costs the APICs (almost) nothing."""
    import httpx
    import respx

    from app.config import LLMClient, get_settings
    from app.connectors import aci_apic
    from app.engine.reasoning import TOOLS
    from tests.test_agent import URL, Script, calls, sse, text

    s = get_settings()
    monkeypatch.setattr(s, "apic_cache_s", 30.0)
    monkeypatch.setattr(s, "apic_max_concurrent", 2)
    aci_apic.reset_cache()
    log, inflight, peak = [], {}, {}
    fab = many_large_sites(8, log, inflight, peak)
    ask_all = calls(*[(t["function"]["name"], {"include_minor": True, "hours": 24, "ip_or_mac": "10.100.0.77"})
                      for t in TOOLS])

    def reply(body):
        return httpx.Response(200, content=sse(ask_all) if "tools" in body else sse(text("Summary.")))

    async def one_answer():
        script = Script(*[reply] * (s.llm_tool_rounds + 1))
        with respx.mock:
            respx.post(URL).mock(side_effect=script)
            async with session_scope() as db:
                r = Reasoner(db, apic=fab)
                r.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")
                events = [ev async for ev in r.run("Everything about every site, please")]
        return r, script, events

    t = time.perf_counter()
    r, script, events = await one_answer()
    took = time.perf_counter() - t
    assert "Summary." in "".join(e["text"] for e in events if e["type"] == "token")
    assert {site for site, *_ in log} == {f"DC{i}" for i in range(1, 9)}  # every site was read

    # each (site, class, page) asked once: no repeated reads of the same data inside one answer
    assert len(log) == len(set(log)), [x for x in set(log) if log.count(x) > 1][:5]
    epg_pages = sum(1 for site, cls, *_ in log if cls == "fvAEPg.json" and site == "DC1")
    assert epg_pages <= 10  # 10k EPGs at 1,000 per page, if EPGs were needed at all
    ep_reads = [x for x in log if x[1] == "fvCEp.json"]
    assert all(x[3] for x in ep_reads)  # endpoint lookups are always filtered on the APIC: no 20k dumps
    assert max(peak.values()) <= 2, peak  # MAMBA_APIC_MAX_CONCURRENT per APIC cluster

    tool_chars = max(sum(len(m.get("content") or "") for m in b["messages"] if m["role"] == "tool")
                     for b in script.bodies)
    assert tool_chars <= s.llm_context_chars, tool_chars
    assert took < 60, f"8 large sites took {took:.1f}s"

    before = len(log)
    await one_answer()  # same questions within the cache window
    repeat = len(log) - before
    assert repeat <= 16, repeat  # only the audit-log reads (their time filter moves) may go out again
    await fab.aclose()
