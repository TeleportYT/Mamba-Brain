"""Shift handover email: shift windows, facts, Hebrew RTL email, delivery to a local SMTP sink."""

import email
import email.policy
import socketserver
import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx

from app.config import LLMClient, get_settings
from app.db import session_scope
from app.engine import handover
from app.models import Alert, AlertSource, AlertState, Severity, Suggestion

TZ = ZoneInfo("Asia/Jerusalem")


class _Sink(socketserver.StreamRequestHandler):
    """Just enough SMTP to accept one message per session (no TLS, no auth)."""

    def handle(self):
        w = lambda line: self.wfile.write((line + "\r\n").encode())  # noqa: E731
        w("220 sink ready")
        rcpt, data = [], None
        while True:
            line = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
            cmd = line[:4].upper()
            if cmd in ("EHLO", "HELO"):
                w("250-sink")
                w("250 8BITMIME")
            elif cmd == "MAIL":
                w("250 ok")
            elif cmd == "RCPT":
                rcpt.append(line.split(":", 1)[1].strip(" <>"))
                w("250 ok")
            elif cmd == "DATA":
                w("354 go")
                buf = []
                while (chunk := self.rfile.readline()) not in (b".\r\n", b""):
                    buf.append(chunk[1:] if chunk.startswith(b"..") else chunk)
                data = b"".join(buf)
                self.server.got.append((rcpt, data))
                w("250 queued")
            elif cmd == "QUIT" or not line:
                w("221 bye")
                return
            else:
                w("250 ok")


@pytest.fixture
def sink(monkeypatch):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Sink)
    srv.got = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    s = get_settings()
    monkeypatch.setattr(s, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(s, "smtp_port", srv.server_address[1])
    monkeypatch.setattr(s, "handover_to", "noc-shift@corp.local; noc-leads@corp.local")
    monkeypatch.setattr(s, "handover_from", "the-watcher@corp.local")
    monkeypatch.setattr(s, "handover_times", "07:00,15:00,23:00")
    yield srv
    srv.shutdown()


def test_shift_window(monkeypatch):
    monkeypatch.setattr(get_settings(), "handover_times", "07:00,15:00,23:00")
    start, end = handover.shift_window(datetime(2026, 12, 11, 15, 2, tzinfo=TZ))
    assert (start.hour, end.hour, end.day) == (7, 15, 11)
    start, end = handover.shift_window(datetime(2026, 12, 11, 3, 0, tzinfo=TZ))  # night shift ended at 23:00
    assert (start.day, start.hour, end.day, end.hour) == (10, 15, 10, 23)
    start, end = handover.shift_window(datetime(2026, 12, 11, 6, 58, tzinfo=TZ))  # cron fired a bit early
    assert (start.hour, end.hour, end.day) == (23, 7, 11)


async def _seed(now: datetime):
    async with session_scope() as s:
        s.add(Alert(fingerprint="ho-old", source=AlertSource.aci, severity=Severity.critical, state=AlertState.verified,
                    title="HO old link down", object_dn="topology/pod-1/node-101", first_seen=now - timedelta(days=1)))
        s.add(Alert(fingerprint="ho-new", source=AlertSource.avi, severity=Severity.major, state=AlertState.verified,
                    title="HO new VS degraded", object_dn="vs-intranet", first_seen=now - timedelta(hours=2)))
        s.add(Alert(fingerprint="ho-gone", source=AlertSource.grafana, severity=Severity.critical,
                    state=AlertState.resolved, title="HO cleared BGP", object_dn="border-leaf-201",
                    first_seen=now - timedelta(hours=5),
                    transitions=[{"at": (now - timedelta(hours=1)).isoformat(), "to": "down"}]))
        s.add(Suggestion(key="ho-f1", category="drift", title="HO new finding", created_at=now - timedelta(hours=3)))
        await s.commit()


def _shift_ending_now(monkeypatch) -> datetime:
    end = datetime.now(TZ).replace(second=0, microsecond=0)
    monkeypatch.setattr(get_settings(), "handover_times", f"{end - timedelta(hours=8):%H:%M},{end:%H:%M}")
    return end


async def test_handover_email_delivered_to_relay(sink, monkeypatch):
    end = _shift_ending_now(monkeypatch)
    await _seed(end.astimezone(UTC))
    async with session_scope() as s:
        r = await handover.run(s, now=end)  # stub model: the fixed Hebrew layout
    assert r["sent"] and r["summary_by"] == "template"
    rcpt, raw = sink.got[-1]
    assert rcpt == ["noc-shift@corp.local", "noc-leads@corp.local"]
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["Subject"].startswith("העברת משמרת") and msg["From"] == "the-watcher@corp.local"
    html = msg.get_body(("html",)).get_content()
    text = msg.get_body(("plain",)).get_content()
    assert 'dir="rtl"' in html and "HO new VS degraded" in html and "(חדש)" in html
    assert "HO cleared BGP" in text and "נסגרו במשמרת" in text
    assert "HO old link down" in text
    # the simulator's APIC changes of this shift, from both sites, and the expiring payments cert
    assert "netops-dana" in text and "[DC1]" in text and "payments" in text
    assert "HO new finding" in text


async def test_model_writes_the_summary_and_falls_back(monkeypatch, sink):
    llm = LLMClient(provider="openai_compat", base_url="http://litellm:4000/v1", model="qwen", retries=0)
    monkeypatch.setattr(handover, "get_llm", lambda role="main": llm)
    with respx.mock:
        route = respx.post("http://litellm:4000/v1/chat/completions").mock(return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": "- vs-payments עדיין למטה.\n- שינוי מהירות ב-eth1/49."}}]}))
        _shift_ending_now(monkeypatch)
        async with session_scope() as s:
            r = await handover.run(s, deliver=False)
        assert r["summary_by"] == "model" and "<li>vs-payments עדיין למטה.</li>" in r["html"]
        sent = route.calls[0].request.content.decode()
        assert "netops-dana" in sent  # the facts went to the on-prem model, not anywhere else
        route.mock(return_value=httpx.Response(500))
        async with session_scope() as s:
            r = await handover.run(s, deliver=False)
        assert r["summary_by"] == "template" and "התראות פתוחות" in r["text"]


async def test_not_configured_is_an_error_not_a_silent_skip(monkeypatch):
    monkeypatch.setattr(get_settings(), "smtp_host", "")
    async with session_scope() as s:
        with pytest.raises(RuntimeError, match="MAMBA_SMTP_HOST"):
            await handover.run(s)


def test_api_preview_is_admin_only():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        def login(u):
            t = c.post("/api/auth/login", json={"username": u, "password": "mamba"}).json()["token"]
            return {"Authorization": f"Bearer {t}"}
        assert c.get("/api/handover/preview", headers=login("engineer")).status_code == 403
        r = c.get("/api/handover/preview", headers=login("admin.vivien"))
        assert r.status_code == 200 and r.json()["sent"] is False and 'dir="rtl"' in r.json()["html"]
        assert c.post("/api/handover/send", headers=login("admin.vivien")).status_code == 502  # no relay set


def test_worker_schedules_handover_only_when_configured(monkeypatch):
    from app.worker import build_scheduler

    sched, labels = build_scheduler()
    assert "shift_handover" not in labels
    monkeypatch.setattr(get_settings(), "handover_times", "07:00,19:00")
    sched, labels = build_scheduler()
    assert labels["shift_handover"] == "at 07:00, 19:00 Asia/Jerusalem"
