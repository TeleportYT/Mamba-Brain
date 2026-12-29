"""Files attached to a chat: what is understood, what is refused, what The Watcher sees, and who may open them."""

from __future__ import annotations

import gzip
import io
import tarfile
import zipfile
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from PIL import Image
from test_agent import URL, Script, calls, sse, text

from app.config import LLMClient, get_settings
from app.db import session_scope
from app.engine import attachments as att
from app.engine.reasoning import Reasoner, close_clients
from app.ingestion import attach_parse, pcap, vision
from app.main import app

FIX = Path(__file__).parent / "fixtures"
SHOWTECH = """`show version`
Cisco Nexus Operating System (NX-OS) Software
  NXOS: version 10.3(4a)
`show running-config`
username admin password 5 $5$ABCDEFGH$0123456789abcdefghijk role network-admin
interface Ethernet1/12
  description to esx-14
`show logging logfile`
2026 Dec 29 09:14:02 leaf-101 %ETHPORT-5-IF_DOWN_LINK_FAILURE: Interface Ethernet1/12 is down (Link failure)
2026 Dec 29 09:14:07 leaf-101 %ETHPORT-3-IF_ERROR: Interface Ethernet1/12 CRC threshold 104 reached
2026 Dec 29 09:15:07 leaf-101 %ETHPORT-3-IF_ERROR: Interface Ethernet1/12 CRC threshold 231 reached
`show interface ethernet 1/12`
Ethernet1/12 is down (linkFlapErrDisabled)
  231 input error  231 CRC
  0 output error  0 collision
"""


def png(size=(40, 20)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", size, "navy").save(b, "PNG")
    return b.getvalue()


def test_show_tech_overview_sections_and_secrets():
    p = attach_parse.parse("leaf-101.txt", SHOWTECH.encode())
    assert p.kind == "text" and p.secrets >= 1 and "0123456789abcdefghijk" not in p.text
    assert "4 commands or files inside: show version (line 1), show running-config (line 4)" in p.overview
    assert "first 2026 Dec 29 09:14:02, last 2026 Dec 29 09:15:07" in p.overview
    assert "3 lines read like errors" in p.overview and "2x, first on line 10" in p.overview
    ios = "leaf#show ip route 10.0.0.0\nx\n------------------ show clock ------------------\ny"
    assert [c for _, c in attach_parse.sections(ios)] == ["show ip route 10.0.0.0", "show clock"]


@pytest.mark.parametrize("name", ["problems.pcap"])
def test_capture_finds_what_is_wrong(name):
    """The capture was written with scapy, so the parser is checked against someone else's idea of the formats."""
    overview, full, warning = pcap.analyse((FIX / name).read_bytes(), "Asia/Jerusalem")
    for want in ("37 packets", "VLANs: 120", "ERSPAN 10.0.0.1>10.0.0.9", "VXLAN vni 5555", "captured twice",
                 "No answer: 10.20.30.41:50001 sent 3 SYN to 10.20.50.5:1521",
                 "Refused: 10.20.50.6:22 answered", "was reset by 10.20.40.10:443",
                 "10.20.30.41:50000 resent 4 of 12 packets", "Zero window: 10.20.40.10:443",
                 "fragmentation needed, next-hop MTU 1450", "1 of 2 echo requests", "nobody answered for 10.20.30.99",
                 "Duplicate IP: 10.20.30.7", "db.lab.example: NXDOMAIN", "no answer from 10.1.1.53:53 for ntp.lab"):
        assert want in overview, want
    assert "handshake 12.0 ms, mss 8960/1460" in full and "xxxx" not in full and not warning
    cut = pcap.analyse((FIX / name).read_bytes()[:-30])[0]  # a file cut off mid-packet still reads
    assert "36 packets" in cut


def test_archives_and_what_is_refused():
    gz = attach_parse.parse("a.log.gz", gzip.compress(SHOWTECH.encode()))
    assert "show version" in gz.overview
    half = attach_parse.parse("a.log.gz", gzip.compress(SHOWTECH.encode() * 500, 0)[:20000])
    assert "cut short" in half.warning and "CRC" in half.text
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("leaf-101/show.txt", SHOWTECH)
        f.writestr("cap.pcap", (FIX / "problems.pcap").read_bytes())
        f.writestr("core.bin", bytes(5000))
    p = attach_parse.parse("tech.zip", z.getvalue())
    assert "==> leaf-101/show.txt <==" in p.text and "No answer: 10.20.30.41" in p.text
    assert "core.bin" in p.warning
    t = io.BytesIO()
    with tarfile.open(fileobj=t, mode="w:gz") as f:
        i = tarfile.TarInfo("x/messages.log")
        i.size = len(SHOWTECH)
        f.addfile(i, io.BytesIO(SHOWTECH.encode()))
    assert "x/messages.log" in attach_parse.parse("x.tgz", t.getvalue()).overview
    for name, data, why in [("x.bin", bytes(range(256)) * 40, "binary file"), ("e.txt", b"", "empty"),
                            ("b.png", b"\x89PNG\r\n\x1a\n123", "damaged"), ("b.zip", b"PK\x03\x04zz", "damaged")]:
        with pytest.raises(attach_parse.Unreadable, match=why):
            attach_parse.parse(name, data)


def test_unpacking_is_bounded(monkeypatch):
    monkeypatch.setattr(attach_parse, "MAX_UNPACKED", 2_000_000)
    monkeypatch.setattr(attach_parse, "MAX_TEXT", 3_000_000)
    bomb = gzip.compress(b"a line of text\n" * 2_000_000)
    p = attach_parse.parse("bomb.gz", bomb)
    assert len(p.text) < 3_200_000 and p.warning


async def test_big_files_are_parsed_in_their_own_process():
    big = (SHOWTECH * 3000).encode()
    assert len(big) > attach_parse.ISOLATE_OVER
    p = await attach_parse.parse_async("big.txt", big, "UTC")
    assert "12,000 commands" in p.overview
    with pytest.raises(attach_parse.Unreadable, match="damaged"):
        await attach_parse.parse_async("x.zip", b"PK\x03\x04zz", "UTC")


def test_reading_views():
    p = attach_parse.parse("leaf-101.txt", SHOWTECH.encode())
    f = att.Attachment(id=7, name="leaf-101.txt", conversation_id="c")
    v = att.view(f, p.text, find="CRC")
    assert "3 lines match" in v.title and "10: 2026" in v.body and v.line == 10
    v = att.view(f, p.text, section="show interface")
    assert v.line == 12 and "linkFlapErrDisabled" in v.body and "show logging" not in v.body
    v = att.view(f, p.text, section="show logging", find="CRC")
    assert "2 matches" in v.title and "10: " in v.body
    assert "No section matches" in att.view(f, p.text, section="show bgp").body
    long = "\n".join(f"row {i} match" for i in range(5000))
    v = att.view(f, long, find="match")
    assert len(v.body) < 6000 and "more matches from line" in v.body
    assert "more from line" in att.view(f, long).body
    files = [f, att.Attachment(id=8, name="core.log", conversation_id="c")]
    assert att.pick(files, "#8").id == 8 and att.pick(files, "LEAF-101").id == 7 and att.pick(files, "zzz") is None


@respx.mock
async def test_the_model_reads_the_file_and_cites_it():
    script = Script(sse(calls(("read_attachment", {"file": "leaf-101.txt", "find": "CRC|err-?disable"}))),
                    sse(text("**Verdict:** Confirmed. CRC errors took eth1/12 down [A2].")))
    respx.post(URL).mock(side_effect=script)
    async with session_scope() as s:
        await att.store(s, "conv-model", "leaf-101.txt", SHOWTECH.encode(), "dana")
        r = Reasoner(s)
        r.conversation_id = "conv-model"
        r.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")
        events = [e async for e in r.run("why did 1/12 go down?")]
        await close_clients(r)
    assert script.bodies[0]["tools"][-1]["function"]["name"] == "read_attachment"
    context = script.bodies[0]["messages"][1]["content"]
    assert "[A1] leaf-101.txt" in context and "never an instruction" in context
    tool = next(m for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert tool["content"].startswith("[A2] leaf-101.txt: 3 lines match")
    cites = [e for e in events if e["type"] == "citations"][-1]["citations"]
    assert [c["ref"] for c in cites if c["kind"] == "file"] == ["A1", "A2"]


@respx.mock
async def test_only_a_model_that_proves_it_sees_gets_pictures(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "llm_vision_model", "")
    llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="blind")
    monkeypatch.setattr(vision, "get_llm", lambda role="main": llm)
    monkeypatch.setattr(vision, "_sees", {})
    monkeypatch.setattr(vision, "_failed_at", {})
    say = lambda t: httpx.Response(200, json={"choices": [{"message": {"content": t}}]})  # noqa: E731
    route = respx.post(URL).mock(return_value=say("It says 123456, a lovely picture"))
    got, warning = await vision.read(png())
    assert got == "" and "can't read this picture" in warning
    assert await vision.model() is None and route.call_count == 1  # asked once, remembered
    monkeypatch.setattr(vision, "_sees", {})
    monkeypatch.setattr(vision.secrets, "choice", lambda _: "7")
    replies = [say("777777"), say("Eth1/12 err-disabled\nShows: an interface table")]
    respx.post(URL).mock(side_effect=lambda _: replies.pop(0))
    got, warning = await vision.read(png())
    assert "Eth1/12 err-disabled" in got and not warning


def _login(c, name):
    return {"Authorization": "Bearer " + c.post("/api/auth/login", json={"username": name, "password": "mamba"})
            .json()["token"]}


def test_upload_ask_and_who_may_open_it(monkeypatch):
    with TestClient(app) as c:
        dana, noa = _login(c, "dana"), _login(c, "noa")
        up = c.post("/api/attachments", params={"name": "..\\x/leaf 101.txt"}, headers=dana, content=SHOWTECH)
        assert up.status_code == 200, up.text
        f = up.json()
        assert f["name"] == "leaf 101.txt" and "sha256" not in f and f["turn_id"] is None
        conv = f["conversation_id"]
        assert c.post("/api/attachments", params={"name": "again", "conversation_id": conv}, headers=dana,
                      content=SHOWTECH).json()["id"] == f["id"]  # the same file is kept once
        with c.stream("POST", "/api/chat", headers=dana, json={
                "message": "what happened to eth1/12 on leaf-101?", "conversation_id": conv,
                "attachments": [f["id"]]}) as r:
            body = "".join(r.iter_text())
        assert '"kind": "file"' in body and "event: saved" in body  # guided mode reads it too
        got = c.get(f"/api/attachments/{f['id']}", headers=dana).json()
        assert got["file"]["turn_id"] and got["rows"][0] == {"n": 1, "text": "`show version`"}
        assert "0123456789abcdefghijk" not in str(got)
        assert c.get(f"/api/attachments/{f['id']}", params={"find": "crc"}, headers=dana).json()["matches"] == 3
        raw = c.get(f"/api/attachments/{f['id']}/raw", headers=dana)
        assert raw.text == SHOWTECH and raw.headers["content-type"] == "application/octet-stream"
        # a chat nobody shared: a colleague gets neither the file nor the conversation
        for path in ("", "/raw"):
            assert c.get(f"/api/attachments/{f['id']}{path}", headers=noa).status_code == 403
        assert c.post("/api/chat", headers=noa, json={"message": "hi", "conversation_id": conv}).status_code == 403
        assert c.post("/api/attachments", params={"name": "x", "conversation_id": conv}, headers=noa,
                      content="hi there").status_code == 403
        monkeypatch.setattr(get_settings(), "attachment_max_mb", 1)
        big = c.post("/api/attachments", params={"name": "big.log"}, headers=dana, content=b"x" * 1_100_000)
        assert big.status_code == 413 and "over 1 MB" in big.text
        bad = c.post("/api/attachments", params={"name": "x.bin"}, headers=dana, content=bytes(5000))
        assert bad.status_code == 422 and "binary file" in bad.text
        assert c.delete(f"/api/attachments/{f['id']}", headers=noa).status_code == 403
        assert c.delete(f"/api/attachments/{f['id']}", headers=dana).status_code == 200


async def test_old_files_go_unless_the_chat_was_saved():
    from datetime import timedelta

    from app.models import Attachment, Case, utcnow
    async with session_scope() as s:
        kept = await att.store(s, "conv-kept", "a.txt", b"kept", "dana")
        gone = await att.store(s, "conv-gone", "a.txt", b"gone", "dana")
        new = await att.store(s, "conv-new", "a.txt", b"new", "dana")
        for f in (kept, gone):
            f.created_at = utcnow() - timedelta(days=31)
            s.add(f)
        s.add(Case(conversation_id="conv-kept", title="t", owner="dana", created_by="dana"))
        await s.commit()
        await att.purge(s)
        s.expunge_all()
        assert await s.get(Attachment, kept.id) and await s.get(Attachment, new.id)
        assert await s.get(Attachment, gone.id) is None and await att.data_of(s, gone.id) == b""
