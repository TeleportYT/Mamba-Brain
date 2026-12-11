"""Shift handover: a short Hebrew email at each shift change, sent through the on-prem Exchange relay.

What the outgoing shift leaves behind, from the same read-only sources The Watcher uses:
  * alerts still open on the Critical Environment panel (and which ones are new this shift)
  * alerts that cleared during the shift
  * configuration changes on every APIC site during the shift (audit log)
  * audit findings opened during the shift, and how many are open in total
  * Avi certificates expiring soon

The facts are collected deterministically. The model (MAMBA_LLM_FAST_MODEL if set) only turns them
into a few readable Hebrew lines; if it is unavailable the email uses a fixed Hebrew layout, so a
handover is never skipped. The email never leaves the closed network: it goes to the internal SMTP
relay (MAMBA_SMTP_HOST) and to internal recipients only.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import smtplib
import ssl
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import ChatMessage, get_llm, get_secrets, get_settings
from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.models import Alert, AlertState, Suggestion, SuggestionStatus

log = logging.getLogger("mamba.handover")

MAX_ITEMS = 15


@dataclass
class ShiftFacts:
    start: datetime
    end: datetime
    open_alerts: list[dict] = field(default_factory=list)
    resolved: list[dict] = field(default_factory=list)
    changes: list[dict] = field(default_factory=list)
    new_findings: list[dict] = field(default_factory=list)
    open_findings: int = 0
    certs: list[dict] = field(default_factory=list)
    incidents: list[dict] = field(default_factory=list)  # related open alerts and their possible triggers
    unchecked: list[str] = field(default_factory=list)  # sources that could not be read


# ------------------------------------------------------------------ timing --- #
def shift_times() -> list[time]:
    out = []
    for part in get_settings().handover_times.split(","):
        part = part.strip()
        if part:
            h, m = part.split(":")
            out.append(time(int(h), int(m)))
    return sorted(out)


def shift_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """The shift that just ended: from the previous shift change to the latest one (local times)."""
    tz = ZoneInfo(get_settings().tz)
    now = (now or datetime.now(tz)).astimezone(tz)
    times = shift_times() or [time(7, 0), time(19, 0)]
    changes = sorted(datetime.combine(now.date() + timedelta(days=d), t, tz) for d in (-2, -1, 0) for t in times)
    past = [c for c in changes if c <= now + timedelta(minutes=5)]  # a run a little early still counts
    end = past[-1]
    return past[-2], end


def _local(dt: datetime | str | None) -> str:
    if not dt:
        return ""
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(get_settings().tz)).strftime("%d/%m %H:%M")


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# ----------------------------------------------------------------- collect --- #
async def collect(session: AsyncSession, start: datetime, end: datetime,
                  apic: ApicFabric | None = None, avi: AviClient | None = None) -> ShiftFacts:
    f = ShiftFacts(start, end)
    alerts = (await session.exec(select(Alert))).all()
    for a in alerts:
        row = {"severity": str(a.severity), "source": str(a.source), "title": a.title, "object": a.object_dn,
               "since": _local(a.first_seen), "new_this_shift": _aware(a.first_seen) >= start}
        if a.state == AlertState.verified:
            f.open_alerts.append(row)
        elif a.state == AlertState.resolved:
            downs = [t["at"] for t in (a.transitions or []) if t.get("to") == "down"]
            cleared = datetime.fromisoformat(downs[-1]) if downs else _aware(a.last_seen)
            if start <= _aware(cleared) <= end:
                f.resolved.append({**row, "cleared": _local(cleared)})
    f.open_alerts.sort(key=lambda r: (r["severity"] != "critical", r["title"]))

    findings = (await session.exec(select(Suggestion).where(Suggestion.status == SuggestionStatus.open))).all()
    f.open_findings = len(findings)
    f.new_findings = [{"severity": str(x.severity), "category": x.category, "title": x.title}
                      for x in findings if start <= _aware(x.created_at) <= end]

    own_apic, own_avi = apic is None, avi is None
    apic = apic or ApicFabric.from_settings()
    avi = avi or AviClient.from_settings()
    try:
        try:
            since = start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
            for r in await apic.audit_log(since):
                if _aware(datetime.fromisoformat(r["created"].replace("Z", "+00:00"))) <= end:
                    f.changes.append({"site": r.get("site", ""), "at": _local(r["created"]), "user": r["user"],
                                      "action": r["ind"], "object": r["affected"], "what": r["descr"],
                                      "change": r["changeSet"][:160]})
            f.unchecked += [f"APIC {s}" for s in apic.errors]
        except Exception as exc:
            log.warning("handover: APIC audit log unreadable: %s", exc)
            f.unchecked.append("APIC audit log")
        try:
            from app.engine.correlate import correlate

            for inc in await correlate(session, apic, avi):
                if inc.correlated:
                    f.incidents.append({"alerts": [a["title"] for a in inc.alerts], "shared": inc.anchors,
                                        "triggers": [f"{t['user']} {t['action']} {t['object']} "
                                                     f"({t['minutes_before']} min before): {t['change'] or t['what']}"
                                                     for t in inc.triggers[:3]]})
        except Exception as exc:
            log.warning("handover: correlation failed: %s", exc)
        try:
            limit = get_settings().handover_cert_days
            f.certs = [{"name": c.name, "cn": c.common_name, "days_left": c.days_left}
                       for c in await avi.certificates() if c.days_left is not None and c.days_left <= limit]
            f.certs.sort(key=lambda c: c["days_left"])
        except Exception as exc:
            log.warning("handover: Avi certificates unreadable: %s", exc)
            f.unchecked.append("Avi certificates")
    finally:
        if own_apic:
            await apic.aclose()
        if own_avi:
            await avi.aclose()
    return f


# ------------------------------------------------------------------- write --- #
SUMMARY_PROMPT = """את/ה The Watcher, מהנדס/ת הרשת הבכיר/ה של צוות Mamba. כתוב/כתבי סיכום העברת משמרת קצר
בעברית למשמרת הנכנסת, רק מתוך העובדות ב-JSON. בלי להמציא דבר. שמות אובייקטים, צמתים וקודי תקלות נשארים
כמו שהם (באנגלית). עד 120 מילים, 3 עד 6 שורות שמתחילות ב-"- ". קודם מה שדורש פעולה עכשיו (תקלות
קריטיות פתוחות, שינויי תצורה שקרו ממש לפני תקלה, תעודות שפגות בקרוב), אחר כך מה נסגר. אם מקור לא נבדק
(unchecked), כתוב/כתבי זאת במפורש. בלי כותרות ובלי סיום."""


def fallback_summary(f: ShiftFacts) -> str:
    crit = [a for a in f.open_alerts if a["severity"] == "critical"]
    lines = [f"- {len(f.open_alerts)} התראות פתוחות ({len(crit)} קריטיות), "
             f"{sum(a['new_this_shift'] for a in f.open_alerts)} מהן חדשות במשמרת."]
    if f.resolved:
        lines.append(f"- {len(f.resolved)} התראות נסגרו במשמרת.")
    if f.changes:
        lines.append(f"- {len(f.changes)} שינויי תצורה ב-APIC במשמרת.")
    for inc in f.incidents[:2]:
        if inc["triggers"]:
            lines.append(f"- ייתכן ש-{inc['alerts'][0]} נגרם משינוי: {inc['triggers'][0]}.")
    if f.certs:
        c = f.certs[0]
        lines.append(f"- תעודה {c['name']} פגה בעוד {c['days_left']} ימים.")
    if f.unchecked:
        lines.append("- לא נבדק: " + ", ".join(f.unchecked) + ".")
    return "\n".join(lines)


async def summarize(f: ShiftFacts) -> tuple[str, str]:
    """(summary, how): the model's Hebrew lines, or the fixed layout if the model is unavailable."""
    llm = get_llm("fast")
    if llm.provider == "stub":
        return fallback_summary(f), "template"
    facts = _facts_json(f)
    try:
        text = await asyncio.wait_for(llm.complete([ChatMessage("system", SUMMARY_PROMPT),
                                                    ChatMessage("user", facts)], max_tokens=700),
                                      get_settings().llm_plan_timeout_s * 4)
        text = text.strip()
        if text:
            return text, "model"
    except Exception as exc:
        log.warning("handover summary by model failed, using the fixed layout: %s", exc)
    return fallback_summary(f), "template"


def _facts_json(f: ShiftFacts) -> str:
    d = asdict(f)
    d["start"], d["end"] = _local(f.start), _local(f.end)
    for k in ("open_alerts", "resolved", "changes", "new_findings", "certs", "incidents"):
        d[k] = d[k][:MAX_ITEMS]
    return json.dumps(d, ensure_ascii=False)


def subject(f: ShiftFacts) -> str:
    crit = sum(a["severity"] == "critical" for a in f.open_alerts)
    return (f"העברת משמרת {_local(f.end)} | {len(f.open_alerts)} התראות פתוחות ({crit} קריטיות), "
            f"{len(f.changes)} שינויים")


def build_email(f: ShiftFacts, summary: str) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()
    msg["Subject"] = subject(f)
    msg["From"] = s.handover_from or "the-watcher@localhost"
    msg["To"] = ", ".join(_recipients())
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(msg["From"].split("@")[-1] or "localhost"))
    msg.set_content(_plain(f, summary))
    msg.add_alternative(_html(f, summary), subtype="html")
    return msg


def _recipients() -> list[str]:
    return [x.strip() for x in get_settings().handover_to.replace(";", ",").split(",") if x.strip()]


def _plain(f: ShiftFacts, summary: str) -> str:
    out = [f"העברת משמרת: {_local(f.start)} עד {_local(f.end)}", "", summary, ""]
    if f.open_alerts:
        out.append("התראות פתוחות:")
        out += [f"  {a['severity']} [{a['source']}] {a['title']} ({a['object']}) מאז {a['since']}"
                + (" *חדש*" if a["new_this_shift"] else "") for a in f.open_alerts[:MAX_ITEMS]]
    if f.resolved:
        out.append("נסגרו במשמרת:")
        out += [f"  {a['title']} ({a['object']}) נסגר {a['cleared']}" for a in f.resolved[:MAX_ITEMS]]
    if f.changes:
        out.append("שינויי תצורה ב-APIC:")
        out += [f"  {'[' + c['site'] + '] ' if c['site'] else ''}{c['at']} {c['user']} {c['action']} {c['object']}"
                + (f" | {c['change']}" if c["change"] else "") for c in f.changes[:MAX_ITEMS]]
    if f.incidents:
        out.append("התראות קשורות ושינויים שאולי גרמו להן:")
        for inc in f.incidents[:MAX_ITEMS]:
            out.append("  " + " + ".join(inc["alerts"]) + (f" (משותף: {', '.join(inc['shared'])})" if inc["shared"]
                                                           else ""))
            out += [f"    שינוי אפשרי: {t}" for t in inc["triggers"]]
    if f.new_findings:
        out.append(f"ממצאי ביקורת חדשים (סה\"כ פתוחים: {f.open_findings}):")
        out += [f"  {x['severity']} {x['category']}: {x['title']}" for x in f.new_findings[:MAX_ITEMS]]
    if f.certs:
        out.append("תעודות שפגות בקרוב:")
        out += [f"  {c['name']} ({c['cn']}): {c['days_left']} ימים" for c in f.certs[:MAX_ITEMS]]
    out += ["", "The Watcher (קריאה בלבד). לשאלות: צ'אט Mamba Brain."]
    return "\n".join(out)


def _table(title: str, head: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return ""
    e = html.escape
    th = "".join(f'<th style="text-align:right;padding:4px 8px;border-bottom:1px solid #ccd">{e(h)}</th>'
                 for h in head)
    body = "".join("<tr>" + "".join(f'<td style="padding:4px 8px;border-bottom:1px solid #eef">'
                                    f'<bdi>{e(str(c))}</bdi></td>' for c in r) + "</tr>" for r in rows)
    return (f'<h3 style="margin:18px 0 6px;color:#1f3b73">{e(title)}</h3>'
            f'<table style="border-collapse:collapse;font-size:13px">{th}{body}</table>')


def _html(f: ShiftFacts, summary: str) -> str:
    e = html.escape
    bullets = "".join(f"<li>{e(line.lstrip('-• ').strip())}</li>" for line in summary.splitlines() if line.strip())
    parts = [
        _table("התראות פתוחות", ["חומרה", "מקור", "התראה", "אובייקט", "מאז"],
               [[a["severity"] + (" (חדש)" if a["new_this_shift"] else ""), a["source"], a["title"], a["object"],
                 a["since"]] for a in f.open_alerts[:MAX_ITEMS]]),
        _table("התראות קשורות ושינויים שאולי גרמו להן", ["התראות", "משותף", "שינוי אפשרי"],
               [[" + ".join(i["alerts"]), ", ".join(i["shared"]), "; ".join(i["triggers"]) or "-"]
                for i in f.incidents[:MAX_ITEMS]]),
        _table("נסגרו במשמרת", ["התראה", "אובייקט", "נסגר"],
               [[a["title"], a["object"], a["cleared"]] for a in f.resolved[:MAX_ITEMS]]),
        _table("שינויי תצורה ב-APIC", ["אתר", "זמן", "משתמש", "פעולה", "אובייקט", "שינוי"],
               [[c["site"], c["at"], c["user"], c["action"], c["object"], c["change"]] for c in f.changes[:MAX_ITEMS]]),
        _table(f"ממצאי ביקורת חדשים (סה\"כ פתוחים: {f.open_findings})", ["חומרה", "קטגוריה", "ממצא"],
               [[x["severity"], x["category"], x["title"]] for x in f.new_findings[:MAX_ITEMS]]),
        _table("תעודות שפגות בקרוב", ["שם", "CN", "ימים"],
               [[c["name"], c["cn"], c["days_left"]] for c in f.certs[:MAX_ITEMS]]),
    ]
    return (f'<!DOCTYPE html><html lang="he" dir="rtl"><body dir="rtl" style="font-family:Arial,sans-serif;'
            f'color:#1b2430;text-align:right">'
            f'<h2 style="color:#1f3b73;margin:0 0 4px">העברת משמרת</h2>'
            f'<div style="color:#5b6b80">{e(_local(f.start))} עד {e(_local(f.end))}</div>'
            f'<ul style="margin:12px 0;padding-right:18px">{bullets}</ul>{"".join(parts)}'
            f'<p style="color:#8a97a8;font-size:12px;margin-top:20px">The Watcher (קריאה בלבד)</p></body></html>')


# -------------------------------------------------------------------- send --- #
def _send_sync(msg: EmailMessage) -> None:
    s = get_settings()
    from app.connectors.readonly import ssl_context

    ctx = ssl_context(s.tls_verify())
    if not isinstance(ctx, ssl.SSLContext):
        ctx = ssl.create_default_context() if ctx else ssl._create_unverified_context()  # noqa: S323
    secret = get_secrets()
    user, password = secret.get("smtp", "username", ""), secret.get("smtp", "password", "")
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
        smtp.ehlo()
        mode = s.smtp_starttls.lower()
        if mode == "always" or (mode == "auto" and smtp.has_extn("starttls")):
            smtp.starttls(context=ctx)
            smtp.ehlo()
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


async def send(msg: EmailMessage) -> None:
    s = get_settings()
    if not s.smtp_host or not _recipients():
        raise RuntimeError("set MAMBA_SMTP_HOST and MAMBA_HANDOVER_TO to send the shift handover")
    await asyncio.to_thread(_send_sync, msg)


async def run(session: AsyncSession, now: datetime | None = None, *, deliver: bool = True,
              apic: ApicFabric | None = None, avi: AviClient | None = None) -> dict[str, Any]:
    start, end = shift_window(now)
    f = await collect(session, start, end, apic, avi)
    summary, how = await summarize(f)
    msg = build_email(f, summary)
    if deliver:
        await send(msg)
    return {"subject": msg["Subject"], "to": _recipients(), "summary_by": how, "sent": deliver,
            "text": _plain(f, summary), "html": _html(f, summary),
            "counts": {"open": len(f.open_alerts), "resolved": len(f.resolved), "changes": len(f.changes),
                       "new_findings": len(f.new_findings), "certs": len(f.certs)}, "unchecked": f.unchecked}
