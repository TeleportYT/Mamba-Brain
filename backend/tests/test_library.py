"""Files by name: a question about a file the Brain page shows is answered from that file, or says why it can't be."""

import json

import pytest
import respx
from sqlalchemy import delete

from app.config import LLMClient
from app.db import session_scope
from app.engine import library
from app.engine.reasoning import Reasoner, close_clients
from app.ingestion.embedder import upsert_document
from app.ingestion.parsers import ParsedDoc, Section
from app.models import ChatTurn, DocChunk, DocReview, Document
from tests.test_agent import URL, Script, answer, calls, sse, text

ROOT = "/tmp/libtest/"


def item(name: str, title: str = "", where: str = "Share / Plans", parts: int = 3, id_: int = 1) -> library.Item:
    return library.Item(id_, name, title or library.stem(name), ROOT + name, where, "txt", parts)


NAMES = ["Storage-Migration-Plan-2026.docx", "Storage-Replication-HLD.docx", "Backup-Policy.pdf",
         "DC-Network-Standards-v3.1.docx", "DC-Network-Standards-v3.2.docx", "FirewallCutoverRunbook.txt",
         "תוכנית-מעבר-אחסון.docx", "RB-NET-02_uplink-errors-flapping.txt"]
ITEMS = [item(n, id_=i) for i, n in enumerate(NAMES, 1)]


@pytest.mark.parametrize("question,name", [
    ("what did you learn from the storage migration plan?", NAMES[0]),
    ("summarise Storage-Migration-Plan-2026.docx", NAMES[0]),
    ("tell me about the firewall cutover runbook", NAMES[5]),
    ("מה כתוב בתוכנית מעבר האחסון?", NAMES[6]),
    ("מה למדת מהקובץ Backup-Policy", NAMES[2]),
    ("what's in the DC network standards v3.2 doc", NAMES[4]),
])
def test_a_file_is_found_by_the_name_people_use(question, name):
    found = library.named_in(ITEMS, question)
    assert found and found[0].item.name == name and found[0].explicit


@pytest.mark.parametrize("question", ["is anything on fire right now?", "which leaf is 10.20.1.10 behind?",
                                      "how is the storage doing?", "מה המצב הנוכחי של הסביבה?", "hi", ""])
def test_a_question_that_names_no_file_pulls_none_in(question):
    assert not any(m.explicit for m in library.named_in(ITEMS, question))


def test_pick_asks_instead_of_guessing_between_versions():
    hit, others = library.pick(ITEMS, "DC network standards")
    assert hit is None and {i.name for i in others} == {NAMES[3], NAMES[4]}
    assert library.pick(ITEMS, "#3")[0].name == NAMES[2]
    assert library.pick(ITEMS, "uplink errors")[0].name == NAMES[7]
    assert library.pick(ITEMS, "holiday calendar") == (None, [])


async def add(s, name: str, sections: list[Section], **kw) -> Document:
    d = Document(path=ROOT + name, sha256=name, doc_type="txt", title=library.stem(name), **kw)
    await upsert_document(s, d, ParsedDoc("txt", d.title, sections))
    return d


@pytest.fixture
async def shelf():
    """A plan that never says its own name, a file that could not be read, and one waiting for approval."""
    async with session_scope() as s:
        plan = await add(s, "Quasar-Relocation-Plan.txt", [
            Section("Wave one moves arrays A and B on 12 January.", {"heading": "Waves"}),
            Section("Wave two moves array C.", {"heading": "Waves"}),
            *[Section(f"Cable list row {i}: " + "x" * 900, {"heading": f"Cables {i}"}) for i in range(8)],
            Section("Contact the vendor hotline before power off.", {"heading": "Contacts"})])
        bad = Document(path=ROOT + "Quasar-Diagram.vsdx", sha256="", doc_type="vsdx", error="not a zip file")
        s.add(bad)
        s.add(DocReview(path=ROOT + "Quasar-Budget.xlsx", title="Quasar-Budget", doc_type="xlsx", status="pending"))
        await s.commit()
        ids = [plan.id, bad.id]
    yield ids
    async with session_scope() as s:
        await s.exec(delete(DocChunk).where(DocChunk.document_id.in_(ids)))
        await s.exec(delete(Document).where(Document.id.in_(ids)))
        await s.exec(delete(DocReview).where(DocReview.path.startswith(ROOT)))
        await s.commit()


async def talk(script: Script, question: str, conversation: str = ""):
    """Like test_agent.ask, without an index run: that would drop the shelf, which is in no source."""
    respx.post(URL).mock(side_effect=script)
    async with session_scope() as s:
        r = Reasoner(s)
        r.conversation_id = conversation
        r.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")
        events = [ev async for ev in r.run(question)]
        await close_clients(r)
    return r, events


async def test_reading_by_part_by_word_and_by_question(shelf):
    async with session_scope() as s:
        plan = next(i for i in await library.catalog(s) if i.id == shelf[0])
        first = await library.read(s, plan)
        assert "Wave one" in first.chunks[0].text and "more: part=" in first.head and "3: Cables 0" in first.head
        found = await library.read(s, plan, find="HOTLINE|nothing")
        assert [c.ordinal for c in found.chunks] == [10]
        near = await library.read(s, plan, question="who do we contact in the relocation plan?", budget=1000)
        assert any("hotline" in c.text for c in near.chunks)
        assert "No part contains" in (await library.read(s, plan, find="zebra")).head


async def test_known_but_unusable_files_say_why(shelf):
    async with session_scope() as s:
        r = Reasoner(s)
        bad = (await r.call_tool("read_team_file", {"file": "quasar diagram"}))[0].body
        assert "none of its content" in bad and "not a zip file" in bad
        waiting = (await r.call_tool("read_team_file", {"file": "quasar budget"}))[0].body
        assert "approve" in waiting
        listed = (await r.call_tool("team_files", {"name": "quasar"}))[0].body
        assert "3 file(s)" in listed
        assert "Known but not usable" in (await r.call_tool("team_files", {}))[0].body


@respx.mock
async def test_the_model_gets_the_named_file_before_it_decides_anything(shelf):
    script = Script(
        sse(text("It moves the arrays in two waves [S2].")))
    r, events = await talk(script, "what did you learn from the quasar relocation plan?")
    sent = json.dumps(script.bodies[0]["messages"])
    assert "Quasar-Relocation-Plan.txt" in sent and "Wave one moves arrays" in sent
    assert answer(events).startswith("It moves") and not any(e.kind == "live" for e in r.evidence)
    cites = [e for e in events if e["type"] == "citations"][-1]["citations"]
    assert any(c["source"].get("chunk_id") for c in cites)


@respx.mock
async def test_a_follow_up_knows_which_file_it_is_about(shelf):
    script = Script(sse(calls(("read_team_file", {"file": f"#{shelf[0]}", "find": "hotline"}))), sse(text("ok")))
    async with session_scope() as s:
        s.add(ChatTurn(conversation_id="lib-1", username="u", role="assistant", content="Two waves [S2].", citations=[
            {"ref": "S2", "kind": "doc", "title": "x", "source": {"path": ROOT + "Quasar-Relocation-Plan.txt"}}]))
        await s.commit()
    await talk(script, "and what else does it say?", "lib-1")
    assert "Quasar-Relocation-Plan.txt" in json.dumps(script.bodies[0]["messages"])
    assert "vendor hotline" in json.dumps(script.bodies[1]["messages"])


async def test_guided_mode_does_not_drop_faults_on_a_question_about_a_file(shelf):
    async with session_scope() as s:
        r = Reasoner(s)
        _ = [ev async for ev in r.run("what does the quasar relocation plan say?")]
    assert r.mode == "guided" and any("Wave one" in e.body for e in r.evidence)
    assert not any(e.title.startswith("APIC") for e in r.evidence)


async def test_awareness_is_built_from_real_records(shelf):
    async with session_scope() as s:
        r = Reasoner(s)
        r.asked_by = "dana"
        said = await r._situation()
    assert "talking with dana" in said and "Files: you have read" in said and "wait(s) for approval" in said
    assert len(said) < 3000
