"""Critical-alert email: off by default, config-gated, severity-gated, delivered to a local SMTP sink."""

import email
import email.policy
import socketserver
import threading

import pytest

from app.config import get_settings
from app.engine import alert_email
from app.models import Alert, AlertSource, Severity


class _Sink(socketserver.StreamRequestHandler):
    """Just enough SMTP to accept one message per session (no TLS, no auth)."""

    def handle(self):
        w = lambda line: self.wfile.write((line + "\r\n").encode())  # noqa: E731
        w("220 sink ready")
        rcpt = []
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
                self.server.got.append((rcpt, b"".join(buf)))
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
    monkeypatch.setattr(s, "alert_email_to", "mamba-l3@corp.local; mamba-leads@corp.local")
    monkeypatch.setattr(s, "alert_email_from", "the-watcher@corp.local")
    monkeypatch.setattr(s, "alert_email_min_severity", "critical")
    yield srv
    srv.shutdown()


def _alert(sev=Severity.critical) -> Alert:
    return Alert(fingerprint="aci:node-101:down", source=AlertSource.aci, severity=sev,
                 title="Spine node down", detail="node-101 lost its APIC session",
                 object_dn="topology/pod-1/node-101", verification="Confirmed unreachable on two reads.")


def test_off_by_default():
    """With no recipients set, nothing is enabled and nothing sends."""
    s = get_settings()
    assert s.alert_email_to == ""  # the shipped default
    assert not alert_email.enabled()
    assert not alert_email.should_send(_alert())


def test_needs_smtp_host(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "alert_email_to", "x@corp.local")
    monkeypatch.setattr(s, "smtp_host", "")
    assert not alert_email.should_send(_alert())


def test_severity_floor(sink):
    """Default floor is critical: a major alert does not mail; raise the floor to include it."""
    s = get_settings()
    assert alert_email.should_send(_alert(Severity.critical))
    assert not alert_email.should_send(_alert(Severity.major))
    s.alert_email_min_severity = "major"
    assert alert_email.should_send(_alert(Severity.major))
    assert not alert_email.should_send(_alert(Severity.minor))


async def test_delivered_to_relay(sink):
    await alert_email.send_for(_alert())
    rcpt, raw = sink.got[-1]
    assert rcpt == ["mamba-l3@corp.local", "mamba-leads@corp.local"]
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["From"] == "the-watcher@corp.local"
    assert "CRITICAL" in msg["Subject"] and "Spine node down" in msg["Subject"]
    assert "node-101" in msg.get_body(("plain",)).get_content()


async def test_sender_falls_back_to_digest_from(sink, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "alert_email_from", "")
    monkeypatch.setattr(s, "digest_from", "watcher-digest@corp.local")
    await alert_email.send_for(_alert())
    _, raw = sink.got[-1]
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["From"] == "watcher-digest@corp.local"


async def test_send_never_raises_on_relay_failure(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "alert_email_to", "x@corp.local")
    monkeypatch.setattr(s, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(s, "smtp_port", 1)  # nothing listening
    await alert_email.send_for(_alert())  # must swallow the connection error
