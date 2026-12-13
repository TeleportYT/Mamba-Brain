"""Blameless postmortem drafts from the incident memory, and the links around an incident.

`draft()` gathers only recorded facts about a past incident (PastIncident):
* what, where, severity, when it started and cleared (local time), how long
* APIC changes in the two hours before it started (possible triggers) and the ones recorded before it cleared
* other incidents that overlapped it, and how often this kind of problem happened before, with the fixes
* the fix the team wrote down, and the runbook that covers the symptom

The model writes the postmortem from those facts only (root cause marked "(hypothesis)" unless the team's own
note confirms it); without a model a fixed template is filled. The draft is staged like any learning, as a
pending "lesson" tagged incident:<id>; an admin edits and approves it, then it is indexed and cited.

`related()` is the link graph Redbull's brain gets from cross-references: for one incident, its postmortem,
the runbooks for it, the incidents like it and the changes around it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import ChatMessage, get_llm, get_settings
from app.models import MemoryProposal, PastIncident, ProposalStatus

log = logging.getLogger("mamba.postmortem")
TRIGGER_LEAD = timedelta(hours=2)
OVERLAP = timedelta(minutes=30)
MAX_LIST = 8

PROMPT = """You are The Watcher, a senior Level 3 engineer on the Mamba team. Write a short BLAMELESS postmortem
draft in Markdown from the JSON facts only. Never invent times, objects, people's actions or causes.
Sections, in this order:
## Summary (2-3 sentences)
## Impact (object, severity, duration; say what is unknown)
## Timeline (local time; a Markdown table: Time | Event, from the facts only)
## Root cause (if the team's resolution states it, say so; otherwise give the most likely cause from the facts
   and mark it "(hypothesis)"; an APIC change shortly before the start is a candidate trigger, not a proven cause)
## Contributing factors (repeats, overlapping incidents, missing runbook; only what the facts show)
## Action items (3-5 checkboxes "- [ ]": read-only checks to confirm the cause, and prevention ideas;
   never claim anything was changed)
Describe systems and decisions, never blame people. Keep object names, codes and DNs exactly as written.
Write in {language}. No title line, no closing remarks."""


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _local(dt: datetime | str) -> str:
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    return _aware(dt).astimezone(ZoneInfo(get_settings().tz)).strftime("%Y-%m-%d %H:%M")


async def facts(session: AsyncSession, incident_id: int, apic: Any = None) -> dict[str, Any]:
    from app.engine import history, procedures

    r = await session.get(PastIncident, incident_id)
    if r is None:
        raise KeyError(incident_id)
    start, end = _aware(r.started_at), _aware(r.resolved_at)
    f: dict[str, Any] = {
        "incident_id": r.id, "title": r.title, "object": r.object_dn, "source": r.source, "severity": r.severity,
        "started": _local(start), "cleared": _local(end), "duration_min": max(1, r.duration_s // 60),
        "team_resolution": r.resolution, "resolution_by": r.resolved_by,
        "changes_before_clear": [
            {"at": _local(c["created"]) if c.get("created") else "", "user": c.get("user", ""),
             "action": c.get("ind", ""), "object": c.get("affected", ""), "change": str(c.get("changeSet", ""))[:160]}
            for c in (r.changes_near or [])][:MAX_LIST],
        "changes_before_start": [], "unchecked": [],
    }
    # candidate triggers: APIC changes in the two hours before it started (read-only audit log)
    if r.source == "aci":
        from app.connectors.aci_apic import ApicFabric

        own = apic is None
        apic = apic or ApicFabric.from_settings()
        try:
            since = (start - TRIGGER_LEAD).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
            rows = [c for c in await apic.audit_log(since)
                    if _aware(datetime.fromisoformat(c["created"].replace("Z", "+00:00"))) <= start]
            f["changes_before_start"] = [{"at": _local(c["created"]), "user": c["user"], "action": c["ind"],
                                          "object": c["affected"], "change": c["changeSet"][:160]}
                                         for c in rows[:MAX_LIST]]
        except Exception as exc:
            log.info("postmortem: APIC audit log unreadable: %s", exc)
            f["unchecked"].append("APIC audit log before the start")
        finally:
            if own:
                await apic.aclose()
    others = (await session.exec(select(PastIncident).where(PastIncident.id != r.id))).all()
    f["overlapping"] = [{"incident_id": o.id, "title": o.title, "object": o.object_dn, "started": _local(o.started_at)}
                        for o in others if _aware(o.started_at) <= end + OVERLAP
                        and _aware(o.resolved_at) >= start - OVERLAP][:MAX_LIST]
    matches = [m for m in await history.similar(session, r.source, r.title, r.object_dn, r.fingerprint, k=4)
               if m.incident.id != r.id or m.times > 1]
    f["repeats"] = [{"why": m.why, "times": m.times - (1 if m.incident.fingerprint == r.fingerprint else 0),
                     "fixes": m.fixes[:3]} for m in matches]
    procs = await procedures.find(session, f"{r.title} {r.object_dn}", k=2)
    f["runbooks"] = [{"title": p.title, "path": p.path} for p in procs]
    return f


def template(f: dict[str, Any]) -> str:
    """The draft without a model: every recorded fact in place, the rest marked for the team to fill in."""
    rows = [(f["started"], f"Started: {f['title']} on {f['object']}")]
    rows += [(c["at"], f"APIC change before the start: {c['user']} {c['action']} {c['object']}")
             for c in f["changes_before_start"]]
    rows += [(c["at"], f"APIC change before it cleared: {c['user']} {c['action']} {c['object']}")
             for c in f["changes_before_clear"]]
    rows.append((f["cleared"], "Cleared"))
    rows.sort()
    trig = f["changes_before_start"][0] if f["changes_before_start"] else None
    cause = (f"Per the team: {f['team_resolution']}" if f["team_resolution"] else
             (f"(hypothesis) The APIC change by {trig['user']} on {trig['object']} at {trig['at']} came shortly "
              "before the start; confirm or rule it out." if trig else "(to fill in) No recorded change or note "
              "points to a cause yet."))
    repeats = [f"Seen before: {x['why']} ({x['times']}x)" + (f"; fixed by: {' | '.join(x['fixes'])}" if x["fixes"]
                                                             else "") for x in f["repeats"] if x["times"]]
    overl = [f"Overlapped with #{o['incident_id']} {o['title']} on {o['object']}" for o in f["overlapping"]]
    out = [
        "## Summary",
        f"{f['title']} on {f['object']} ({f['severity']}) lasted {f['duration_min']} min, from {f['started']} "
        f"to {f['cleared']}." + (f" Fix recorded by the team: {f['team_resolution']}" if f["team_resolution"] else ""),
        "", "## Impact",
        f"- Object: {f['object']}\n- Severity: {f['severity']}\n- Duration: {f['duration_min']} min\n"
        "- Users and services affected: (to fill in)",
        "", "## Timeline", "| Time | Event |", "|---|---|", *[f"| {t} | {e} |" for t, e in rows],
        "", "## Root cause", cause,
        "", "## Contributing factors", *([f"- {x}" for x in repeats + overl] or ["- (to fill in)"]),
        *(["- No runbook covers this symptom yet"] if not f["runbooks"] else []),
        "", "## Action items",
        "- [ ] Confirm the root cause with a read-only check on the object and the changes above",
        *(["- [ ] Write a runbook for this symptom"] if not f["runbooks"] else []),
        *(["- [ ] Find why it keeps coming back"] if any(x["times"] for x in f["repeats"]) else []),
        "- [ ] (to fill in)",
    ]
    if f["unchecked"]:
        out += ["", "_Not checked: " + ", ".join(f["unchecked"]) + "._"]
    return "\n".join(out)


async def write(f: dict[str, Any], language: str = "English") -> tuple[str, str]:
    """(markdown, how): the model's draft, or the template when there is no model or it fails."""
    llm = get_llm()
    if llm.provider == "stub":
        return template(f), "template"
    try:
        text = await asyncio.wait_for(llm.complete([ChatMessage("system", PROMPT.format(language=language)),
                                                    ChatMessage("user", json.dumps(f, ensure_ascii=False))],
                                                   max_tokens=1400), get_settings().llm_plan_timeout_s * 4)
        if text.strip().startswith("##"):
            return text.strip(), "model"
    except Exception as exc:
        log.warning("postmortem by model failed, using the template: %r", exc)
    return template(f), "template"


def header(f: dict[str, Any], how: str) -> str:
    return (f"# Postmortem draft: {f['title']} on {f['object']}\n\n"
            f"_Incident #{f['incident_id']}, {f['started']} to {f['cleared']}. Drafted by The Watcher "
            f"({'model' if how == 'model' else 'template'}) from recorded facts; review before approving._\n\n")


async def stage(session: AsyncSession, incident_id: int, user: str, apic: Any = None,
                language: str = "English") -> tuple[MemoryProposal, str]:
    """Draft and stage it (or refresh the pending draft for the same incident)."""
    from app.engine import learning

    f = await facts(session, incident_id, apic)
    body, how = await write(f, language)
    content = header(f, how) + body
    tag = f"incident:{incident_id}"
    pending = [p for p in (await session.exec(select(MemoryProposal).where(
        MemoryProposal.status == ProposalStatus.pending))).all() if tag in (p.tags or [])]
    conf = "observed" if f["team_resolution"] else "hypothesis"
    if pending:
        p = pending[0]
        p.content = content[:8000]
        learning.set_trust(p, conf)
        session.add(p)
        await session.commit()
        await session.refresh(p)
        return p, how
    p = await learning.stage(session, content, "lesson", "postmortem", user, [tag], confidence=conf)
    return p, how


async def related(session: AsyncSession, incident_id: int) -> dict[str, Any]:
    """Everything linked to one incident, without asking the model."""
    from app.engine import history, procedures

    r = await session.get(PastIncident, incident_id)
    if r is None:
        raise KeyError(incident_id)
    tag = f"incident:{incident_id}"
    pms = [p for p in (await session.exec(select(MemoryProposal))).all()
           if tag in (p.tags or []) and p.status != ProposalStatus.rejected]
    sim = [m for m in await history.similar(session, r.source, r.title, r.object_dn, r.fingerprint, k=4)
           if m.incident.id != r.id]
    procs = await procedures.find(session, f"{r.title} {r.object_dn}", k=3)
    return {"incident": history.as_dict(history.Match(1.0, "", r, 1, [r.resolution] if r.resolution else [])),
            "postmortems": [{"id": p.id, "status": str(p.status.value if hasattr(p.status, "value") else p.status),
                             "path": f"memory://proposal/{p.id}", "by": p.submitted_by} for p in pms],
            "runbooks": [{"title": p.title, "path": p.path} for p in procs],
            "similar": [history.as_dict(m) for m in sim],
            "changes_near": r.changes_near or []}
