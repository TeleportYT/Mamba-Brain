"""A short email to the on-prem team the moment a critical alert is verified.

Off until MAMBA_ALERT_EMAIL_TO is set. It reuses the same Exchange relay as the
environment digest (MAMBA_SMTP_HOST, OpenBao secret/mamba/smtp) and the digest's
sender. Read-only, like everything The Watcher does: the email only reports.

The caller hooks this on the alert.verified transition in critical_triage; it
fires once per transition (an alert that clears and re-raises re-earns verification
and so mails again), so there is no extra de-duplication here.
"""

from __future__ import annotations

import asyncio
import logging
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape as e

from app.config import get_settings
from app.models import Alert, Severity

log = logging.getLogger("mamba.alertmail")

_RANK = {Severity.info: 0, Severity.warning: 1, Severity.minor: 2, Severity.major: 3, Severity.critical: 4}
_SRC = {"aci": "APIC", "avi": "Avi", "grafana": "Grafana"}


def recipients() -> list[str]:
    return [x.strip() for x in get_settings().alert_email_to.replace(";", ",").split(",") if x.strip()]


def _severity(value: object) -> Severity:
    try:
        return value if isinstance(value, Severity) else Severity(str(value))
    except ValueError:
        return Severity.info


def _floor() -> int:
    """The lowest severity that triggers an email (default: critical only)."""
    return _RANK.get(_severity(get_settings().alert_email_min_severity), _RANK[Severity.critical])


def enabled() -> bool:
    s = get_settings()
    return bool(s.smtp_host and recipients())


def should_send(a: Alert) -> bool:
    return enabled() and _RANK.get(_severity(a.severity), 0) >= _floor()


def _source_label(a: Alert) -> str:
    return _SRC.get(str(a.source), str(a.source).upper())


def build_email(a: Alert) -> EmailMessage:
    s = get_settings()
    sev, src = _severity(a.severity), _source_label(a)
    frm = s.alert_email_from or s.digest_from or "the-watcher@localhost"
    msg = EmailMessage()
    msg["Subject"] = f"[{sev.value.upper()}] {src}: {a.title}"[:200]
    msg["From"] = frm
    msg["To"] = ", ".join(recipients())
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(frm.split("@")[-1] or "localhost"))
    lines = [f"{sev.value.upper()} alert verified on {src}", "", a.title]
    if a.detail and a.detail != a.title:
        lines += ["", a.detail]
    if a.object_dn:
        lines += ["", f"Object: {a.object_dn}"]
    if a.verification:
        lines += ["", a.verification]
    tail = "The Watcher (read-only). Open Mamba Brain to investigate."
    lines += ["", f"— {tail}"]
    msg.set_content("\n".join(lines))
    body = [x for x in (a.detail if a.detail != a.title else "", a.verification) if x]
    rows = "".join(f'<p style="margin:8px 0;color:#1b2430">{e(x)}</p>' for x in body)
    dn = (f'<p style="font-family:monospace;font-size:12px;color:#5b6b80;'
          f'word-break:break-all">{e(a.object_dn)}</p>' if a.object_dn else "")
    msg.add_alternative(
        f'<!DOCTYPE html><html><body style="font-family:Arial,sans-serif;color:#1b2430">'
        f'<div style="color:#8a1f1f;font-weight:bold">{e(sev.value.upper())} · {e(src)}</div>'
        f'<h2 style="margin:4px 0 8px;color:#1f3b73">{e(a.title)}</h2>{rows}{dn}'
        f'<p style="color:#8a97a8;font-size:12px;margin-top:20px">{e(tail)}</p>'
        f'</body></html>', subtype="html")
    return msg


async def send_for(a: Alert) -> None:
    """Send the alert email if it is enabled and the alert is severe enough. Never raises."""
    if should_send(a):
        await _deliver(build_email(a), a.fingerprint)


async def _deliver(msg: EmailMessage, fingerprint: str) -> None:
    from app.engine.digest import _send_sync

    try:
        await asyncio.to_thread(_send_sync, msg)
        log.info("critical-alert email sent for %s", fingerprint)
    except Exception as exc:  # noqa: BLE001 — a mail failure must not break the poll
        log.warning("critical-alert email failed for %s: %s", fingerprint, exc)


def notify(a: Alert) -> None:
    """Fire-and-forget from inside the triage loop, so a slow relay never blocks a poll.

    The email is built now, while the alert's fields are still loaded, so the background
    send never touches an ORM object whose session may already have closed."""
    if not should_send(a):
        return
    msg, fp = build_email(a), a.fingerprint
    try:
        asyncio.get_running_loop().create_task(_deliver(msg, fp))
    except RuntimeError:  # no running loop (e.g. a sync test) — send inline
        asyncio.run(_deliver(msg, fp))
