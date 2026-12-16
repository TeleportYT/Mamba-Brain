"""TAC reports: build a report from something Mamba already knows, optionally write it up as a vendor support case,
then sanitize it (app/engine/sanitize.py).

Sources:
* paste       any text: an answer, a log excerpt, a report from elsewhere
* chat        one of The Watcher's answers (and the question before it)
* alert       a live alert, with what was verified and how it changed
* incident    a past incident: the recorded facts used for postmortems (app/engine/postmortem.py)
* environment what runs now: product versions per site and the verified alerts

Style `tac_case` asks the on-prem model to rewrite the facts as a TAC case (problem, impact, environment,
timeline, symptoms, what was checked, the ask). It runs before sanitizing, on-prem; without a model a fixed
template is used. Nothing here leaves the site: export is a separate, reviewed step.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import ChatMessage, get_llm, get_settings
from app.engine import sanitize as S
from app.models import Alert, AlertState, ChatTurn, PastIncident, SanitizeTerm, TacReport

log = logging.getLogger("mamba.tac")
SOURCES = ("paste", "chat", "alert", "incident", "environment")
STYLES = ("as_is", "tac_case")
VENDORS = ("cisco", "vmware", "other", "")
MAX_TEXT = 60_000

PROMPT = """You are The Watcher, a senior Level 3 engineer. Rewrite the material below as a case for the vendor's
Technical Assistance Center (TAC){vendor}. Use the facts only: never invent times, versions, objects, causes or
actions. Keep every name, address, DN, fault code, error message and version EXACTLY as written (they are masked
later). Markdown, English, these sections in this order:
## Problem description (2-4 sentences: what fails, since when, how often)
## Business impact (what is affected; say "unknown" when the facts don't say)
## Environment (products and versions, sites, the objects involved)
## Timeline (local time, a Markdown table Time | Event, from the facts only)
## Symptoms and errors (fault codes and messages verbatim, in code blocks)
## Troubleshooting done (what was checked and what it showed)
## Request to TAC (2-4 concrete questions or asks)
No title line, no closing remarks."""


def _local(dt: datetime | None) -> str:
    if dt is None:
        return ""
    dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(get_settings().tz)).strftime("%Y-%m-%d %H:%M")


def environment_lines() -> list[str]:
    from app.engine import versions

    _live, raw = versions.cached()
    names = {"aci": "APIC", "avi": "Avi Controller", "vsphere": "vCenter", "ndo": "NDO"}
    return [f"- {names.get(p, p)}: {', '.join(v)}" for p, v in sorted(raw.items()) if v]


async def build(session: AsyncSession, source: str, ref: str = "", text: str = "") -> tuple[str, str]:
    """(title, markdown) of the material, before any rewriting or sanitizing."""
    if source == "paste":
        body = text.strip()
        if not body:
            raise ValueError("paste the text of the report")
        first = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "Report")
        return first[:120], body
    if source == "chat":
        turn = await session.get(ChatTurn, int(ref))
        if turn is None or turn.role != "assistant":
            raise KeyError("answer not found")
        q = (await session.exec(select(ChatTurn).where(ChatTurn.conversation_id == turn.conversation_id,
                                                       ChatTurn.role == "user", ChatTurn.id < turn.id)
                                .order_by(ChatTurn.id.desc()).limit(1))).first()  # type: ignore[union-attr]
        question = q.content.strip() if q else ""
        md = ((f"## Question\n\n{question}\n\n" if question else "")
              + f"## Analysis by The Watcher\n\n{turn.content.strip()}")
        return (question.splitlines()[0][:120] if question else "Analysis by The Watcher"), md
    if source == "alert":
        a = await session.get(Alert, int(ref))
        if a is None:
            raise KeyError("alert not found")
        sev = getattr(a.severity, "value", a.severity)
        lines = [f"## {a.title}", "", f"- Source: {getattr(a.source, 'value', a.source)}", f"- Severity: {sev}",
                 f"- Object: `{a.object_dn}`", f"- First seen: {_local(a.first_seen)}",
                 f"- Last seen: {_local(a.last_seen)}", f"- State: {getattr(a.state, 'value', a.state)}"]
        if a.detail:
            lines += ["", "### Detail", "", a.detail.strip()]
        if a.verification:
            lines += ["", "### What was verified", "", a.verification.strip()]
        if a.transitions:
            lines += ["", "### State changes", "", "| Time | Change |", "|---|---|"]
            for t in a.transitions[-12:]:
                if isinstance(t, dict):
                    lines.append(f"| {t.get('at', '')} | {t.get('from', '')} -> {t.get('to', t.get('state', ''))} |")
        raw = {k: v for k, v in (a.raw or {}).items() if k in ("code", "cause", "descr", "rule", "lc", "type",
                                                                 "domain", "subject", "created", "changeSet")}
        if raw:
            lines += ["", "### Raw fault fields", "", "```json",
                      json.dumps(raw, indent=1, ensure_ascii=False)[:4000], "```"]
        return a.title[:120], "\n".join(lines)
    if source == "incident":
        from app.engine import postmortem

        r = await session.get(PastIncident, int(ref))
        if r is None:
            raise KeyError("incident not found")
        try:
            f = await asyncio.wait_for(postmortem.facts(session, int(ref)), 30)
        except Exception as exc:  # the live part (changes before it started) can fail; the record is enough
            log.info("incident facts without the live part: %s", exc)
            f = None
        if f is not None:
            return r.title[:120], f"## {r.title} on `{r.object_dn}`\n\n" + postmortem.template(f)
        return r.title[:120], (f"## {r.title} on `{r.object_dn}`\n\n- Severity: {r.severity}\n"
                               f"- Started: {_local(r.started_at)}\n- Cleared: {_local(r.resolved_at)}\n"
                               f"- Resolution: {r.resolution or 'not recorded'}")
    if source == "environment":
        alerts = (await session.exec(select(Alert).where(Alert.state == AlertState.verified)
                                     .order_by(Alert.last_seen.desc()).limit(40))).all()  # type: ignore[union-attr]
        env = environment_lines() or ["- (versions not read yet: they are refreshed in the background)"]
        lines = ["## Environment state", "", f"_As of {_local(datetime.now(UTC))}._", "", "### Products and versions",
                 "", *env, "", f"### Verified alerts ({len(alerts)})", ""]
        if alerts:
            lines += ["| Severity | Source | Alert | Object | Since |", "|---|---|---|---|---|"]
            lines += [f"| {getattr(a.severity, 'value', a.severity)} | {getattr(a.source, 'value', a.source)} | "
                      f"{a.title} | `{a.object_dn}` | {_local(a.first_seen)} |" for a in alerts]
        else:
            lines.append("None.")
        return "Environment state", "\n".join(lines)
    raise ValueError(f"unknown source {source!r}")


def case_template(title: str, material: str, vendor: str = "") -> str:
    env = environment_lines()
    return "\n".join([
        "## Problem description", "", title, "",
        "## Environment", "", *(env or ["- (fill in: products and versions)"]), "",
        "## Details", "", material.strip(), "",
        "## Request to TAC", "", "- (fill in)",
    ])


async def write_case(title: str, material: str, vendor: str = "") -> tuple[str, str]:
    """(markdown, how): the model's TAC case write-up, or the template."""
    llm = get_llm()
    if llm.provider == "stub":
        return case_template(title, material, vendor), "template"
    env = environment_lines()
    facts = material + ("\n\n## Live product versions\n" + "\n".join(env) if env else "")
    v = {"cisco": " (Cisco)", "vmware": " (VMware by Broadcom)"}.get(vendor, "")
    try:
        text = await asyncio.wait_for(llm.complete([ChatMessage("system", PROMPT.format(vendor=v)),
                                                    ChatMessage("user", facts[:MAX_TEXT])], max_tokens=1800),
                                      get_settings().llm_plan_timeout_s * 4)
        if text.strip().startswith("##"):
            return text.strip(), "model"
    except Exception as exc:
        log.warning("TAC case by model failed, using the template: %r", exc)
    return case_template(title, material, vendor), "template"


async def rules_for(session: AsyncSession, row: TacReport | None = None) -> S.Rules:
    terms = (await session.exec(select(SanitizeTerm))).all()
    mask = [S.Term(kind=t.kind, text=t.text, source="page") for t in terms if t.action == "mask"]
    keep = [t.text for t in terms if t.action == "keep"]
    if row is not None:
        mask += [S.Term(kind=e.get("kind", "name"), text=e.get("text", ""), source="report")
                 for e in row.extra_mask or [] if e.get("text")]
        keep += list(row.extra_keep or [])
    return S.load_rules(mask, keep)


def _store(row: TacReport, m: S.Mapping) -> None:
    row.mapping = [{k: e[k] for k in ("kind", "real", "token", "count")} | {"pkind": e.get("pkind", "")}
                   for e in m.rows()]
    row.nets = dict(m.nets)


def mapping_of(row: TacReport) -> S.Mapping:
    return S.Mapping.load(row.mapping, row.nets)


async def resanitize(session: AsyncSession, row: TacReport) -> TacReport:
    """Sanitize the original again with the current rules. Placeholders already given keep their numbers."""
    rules = await rules_for(session, row)
    old = mapping_of(row)
    res = S.sanitize(row.original, rules, old)
    title = S.sanitize(row.title, rules, res.mapping, recount=False)
    # a name no longer masked (marked "keep") stays in the mapping with count 0: its placeholder is never reused,
    # so a placeholder TAC has already seen always means the same object
    row.sanitized, row.secrets, row.edited, row.safe_title = res.text, res.secrets, False, title.text
    _store(row, res.mapping)
    row.leaks = _check(row, res.mapping, rules)
    row.status = "draft"
    row.approved_by, row.approved_at = "", None
    row.updated_at = datetime.now(UTC)
    return row


async def resanitize_title(session: AsyncSession, row: TacReport) -> None:
    rules = await rules_for(session, row)
    m = mapping_of(row)
    row.safe_title = S.sanitize(row.title, rules, m, recount=False).text
    _store(row, m)


def _check(row: TacReport, m: S.Mapping, rules: S.Rules) -> list[dict[str, Any]]:
    hits = [{**h, "line": 0, "rule": "title: " + h["rule"]} for h in S.leak_check(row.safe_title, m, rules)]
    return hits + S.leak_check(row.sanitized, m, rules)


async def recheck(session: AsyncSession, row: TacReport) -> list[dict[str, Any]]:
    rules = await rules_for(session, row)
    row.leaks = _check(row, mapping_of(row), rules)
    return row.leaks


def export_text(row: TacReport, fmt: str = "md") -> str:
    head = [f"# {row.safe_title}" if fmt == "md" else row.safe_title, ""]
    vendor = {"cisco": "Cisco", "vmware": "VMware by Broadcom"}.get(row.vendor, "")
    meta = [("Case", row.case_number), ("Vendor", vendor),
            ("Prepared", _local(row.approved_at or row.updated_at))]
    head += [f"{k}: {v}" + ("  " if fmt == "md" else "") for k, v in meta if v]
    head += ["", ("_" if fmt == "md" else "") + "Sanitized copy: names, addresses and identifiers are replaced with "
             "consistent placeholders (TENANT-1, EPG-2, 198.18.x.x, host-1.example.net). The same placeholder always "
             "means the same object. Secrets are shown as <redacted>." + ("_" if fmt == "md" else ""), ""]
    return "\n".join(head) + row.sanitized.strip() + "\n"
