"""One check of the whole system, with a report that is safe to copy out of the closed network.

    docker compose exec backend python -m app.syscheck                          # everything but AD sign-in
    docker compose exec backend python -m app.syscheck --ldap-user 'CORP\\me'   # also AD sign-in (asks for a password)

It runs the Health page's checks, the self-check and the contract test, then looks at what those don't cover:
scheduled jobs, permissions and the directory finder, the Networks page, and whether forgotten folders stayed
forgotten. Nothing is changed anywhere.

The report holds ONLY pass/fail, counts, timings, HTTP status codes and error class names. Sites, sources and
integrations are numbered (site-1, source-1), never named. Every line is also matched against the site's denylist
and glossary (app.leakcheck); a line that matches keeps its status and loses its text. For the reason behind a
FAIL, open the Health page or run `python -m app.selfcheck`: those name real systems, so they stay on-site.
Exit code is 1 if anything FAILs.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import re
import sys
import time
from dataclasses import dataclass

from sqlmodel import func, select

from app import contract, selfcheck
from app.config import get_settings
from app.db import session_scope

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
_HEALTH = {"ok": PASS, "warn": WARN, "fail": FAIL, "off": SKIP}
# The only parts of an error that may be shown: "HTTP 403", "ConnectTimeout", "timeout".
_SAFE_REASON = re.compile(r"\bHTTP \d{3}\b|\b[A-Z][A-Za-z]*(?:Error|Exception|Timeout|Forbidden|Unauthorized)\b"
                          r"|\btimeout\b|\bcertificate not trusted\b")


@dataclass
class Line:
    part: str
    check: str
    status: str
    count: int | None = None
    ms: int | None = None
    note: str = ""


class Aliases:
    """Real name -> "site-1", the same one everywhere in a report."""

    def __init__(self) -> None:
        self._n: dict[tuple[str, str], str] = {}

    def __call__(self, kind: str, name: str) -> str:
        key = (kind, name.casefold())
        if key not in self._n:
            self._n[key] = f"{kind}-{sum(k == kind for k, _ in self._n) + 1}"
        return self._n[key]


def reason(text: str) -> str:
    m = _SAFE_REASON.search(text or "")
    return m.group(0) if m else ""


def _system(name: str, alias: Aliases) -> str:
    """'apic:DC1' -> 'apic site-1', 'x_netbox' -> 'integration-1'; a plain name ('grafana') is Mamba's own word."""
    kind, _, site = name.partition(":")
    if site:
        return f"{kind} {alias('site', site)}"
    return alias("integration", name) if name.startswith(("x_", "m_", "mcp_")) else name


async def health_lines(alias: Aliases) -> list[Line]:
    from app.api.system import collect

    out = []
    for r in (await collect())["rows"]:
        label, _, site = r["name"].partition(": ")
        out.append(Line("health", f"{label} {alias('site', site)}" if site else label, _HEALTH[r["status"]],
                        note="" if r["status"] == "ok" else reason(r["detail"])))
    return out


async def selfcheck_lines(alias: Aliases) -> list[Line]:
    rows = await selfcheck.run(argparse.Namespace(ldap_user=None, check_egress=False))
    return [Line("self-check", _system(r.name, alias), r.status, ms=r.ms,
                 note=reason(r.detail) if r.status == FAIL else "") for r in rows]


async def contract_lines(alias: Aliases) -> list[Line]:
    out = []
    for r in await contract.run():
        system = _system(r.system, alias)
        # an integration's endpoint names come from the site's own files: number them too
        check = alias(f"{system} read", r.check).rpartition(" ")[2] if system.startswith("integration") else r.check
        note = "" if r.status == PASS else reason(r.note)
        if r.empty_fields and r.status != PASS and not system.startswith("integration"):
            note = "always empty: " + ", ".join(k for k, n in r.empty_fields.items() if n == r.count)
        out.append(Line("contract", f"{system}: {check}", r.status, r.count, r.ms, note))
    return out


async def job_lines() -> list[Line]:
    from app.jobs import JOBS
    from app.models import WatcherJob

    async with session_scope() as s:
        jobs = {j.id: j for j in (await s.exec(select(WatcherJob))).all()}
    out = []
    for job_id in JOBS:
        j = jobs.get(job_id)
        text = (j.last_status if j else "").lower()
        if j and not j.enabled:
            status, note = SKIP, "paused"
        elif j is None or j.last_run is None:
            # these run once a day (or only when set up), so right after an install there is nothing to judge yet
            status, note = SKIP if job_id in ("nightly_audit", "environment_digest") else WARN, "has not run yet"
        elif text.startswith("error"):
            status, note = FAIL, reason(j.last_status) or "last run failed"
        elif text.startswith("skipped"):
            status, note = SKIP, "nothing to do or not configured"
        else:
            status, note = PASS, ""
        out.append(Line("jobs", job_id, status, ms=j.last_duration_ms if j and j.last_run else None, note=note))
    return out


async def access_lines(user: str | None, password: str) -> list[Line]:
    from app.auth import directory
    from app.auth.ad_ldap import _ldap_authenticate_sync, db_rules, env_rules, user_key

    rules, mode = await db_rules(), await directory.mode()
    out = [Line("access", "group permissions from .env",
                PASS if env_rules() else SKIP if mode == "demo" else FAIL, len(env_rules())),
           Line("access", "group permissions from the Access page", PASS, sum(r.kind == "group" for r in rules)),
           Line("access", "single-user permissions", PASS, sum(r.kind == "user" for r in rules)),
           Line("access", "directory finder", {"demo": SKIP, "off": FAIL}.get(mode, PASS),
                note={"account": "signs in with the stored lookup account",
                      "password": "asks the admin for their AD password", "off": "AD is not configured",
                      "demo": "demo mode"}[mode])]
    if not user or mode in ("demo", "off"):
        out.append(Line("access", "AD sign-in", SKIP, note="run again with --ldap-user to test it"))
        return out
    t = time.perf_counter()
    try:
        p = await asyncio.to_thread(_ldap_authenticate_sync, user, password, rules)
        out.append(Line("access", "AD sign-in", PASS, ms=_ms(t), note=f"level: {p.role}"))
    except Exception as exc:
        out.append(Line("access", "AD sign-in", FAIL, ms=_ms(t), note=type(exc).__name__))
        return out  # a second bind with a bad password would count towards an account lockout
    t = time.perf_counter()
    try:
        found = (await directory.search(user_key(user), "user", user, password))["results"]
        out.append(Line("access", "directory finder finds you", PASS if found else FAIL, len(found), _ms(t)))
    except Exception as exc:
        out.append(Line("access", "directory finder finds you", FAIL, ms=_ms(t), note=type(exc).__name__))
    return out


async def network_lines() -> list[Line]:
    from app import sites
    from app.models import TopoItem, WatcherJob

    async with session_scope() as s:
        job = await s.get(WatcherJob, "network_map")
        rows = (await s.exec(select(TopoItem.kind, TopoItem.state, func.count())
                             .group_by(TopoItem.kind, TopoItem.state))).all()
        from_apic = (await s.exec(select(func.count()).select_from(TopoItem)
                                  .where(TopoItem.kind == "site", TopoItem.origin == "apic"))).one()
    n = {(kind, state): count for kind, state, count in rows}
    out = []
    for kind in ("site", "network", "vrf", "subnet"):
        guess, confirmed = n.get((kind, "guess"), 0), n.get((kind, "confirmed"), 0)
        empty = WARN if job and job.last_run and kind != "subnet" else SKIP
        out.append(Line("networks", {"vrf": "VRFs"}.get(kind, kind + "s"), PASS if guess + confirmed else empty,
                        guess + confirmed, note=f"{confirmed} confirmed, {guess} to check"))
    want = len(sites.current("apic"))
    if want and job and job.last_run:
        out.append(Line("networks", "APIC sites on the map", PASS if from_apic >= want else WARN, from_apic,
                        note=f"{want} configured"))
    return out


async def forget_lines(alias: Aliases) -> list[Line]:
    """Per source: how much is remembered, and that nothing under a forgotten folder is still (or again) there."""
    from app import knowledge_sources as ks
    from app.api.knowledge_sources import _covered, _norm, _rel_of
    from app.models import Document

    async with session_scope() as s:
        sources = await ks.load_rows(s)
        paths = list((await s.exec(select(Document.path))).all())
    out = []
    for r in sources or []:
        name = alias("source", r.name)
        mine = [p for p in paths if ks.owns(r, p)]
        out.append(Line("knowledge", f"{name}: documents remembered", PASS if mine or not r.enabled else WARN,
                        len(mine)))
        skipped = {_norm(r, x) for x in r.exclude or []}
        back = sum(_covered(_norm(r, _rel_of(r, p)), skipped) for p in mine)
        if skipped:
            out.append(Line("knowledge", f"{name}: still remembered after forgetting", FAIL if back else PASS, back,
                            note=f"{len(skipped)} skipped entries"))
    return out or [Line("knowledge", "sources", WARN, 0, note="none on the Sources page")]


def _ms(t: float) -> int:
    return int((time.perf_counter() - t) * 1000)


async def _part(name: str, coro) -> list[Line]:
    try:
        return await coro
    except Exception as exc:  # one broken part must not hide the others
        return [Line(name, "this part could not run", FAIL, note=type(exc).__name__)]


async def run(user: str | None = None, password: str = "") -> list[Line]:
    alias = Aliases()
    lines = await _part("self-check", selfcheck_lines(alias))  # first: it loads the Sites page's sites
    lines = await _part("health", health_lines(alias)) + lines
    lines += await _part("contract", contract_lines(alias))
    lines += await _part("jobs", job_lines())
    lines += await _part("access", access_lines(user, password))
    lines += await _part("networks", network_lines())
    lines += await _part("knowledge", forget_lines(alias))
    return lines


def render(lines: list[Line], denylist: list[re.Pattern[str]]) -> str:
    from app.leakcheck import scan_text

    n = {s: sum(x.status == s for x in lines) for s in (PASS, WARN, FAIL, SKIP)}
    out = [f"Mamba Brain system check, version {os.environ.get('MAMBA_APP_VERSION', 'dev')}"
           + (" (DEMO MODE: sample data, not the real systems)" if get_settings().demo_mode else "")]
    part = ""
    for x in lines:
        if x.part != part:
            part = x.part
            out += ["", part]
        text = x.check, x.note
        if scan_text(f"{x.check}\n{x.note}", denylist, "system check"):
            text = "(hidden: matches a name on the denylist)", ""
        count = "" if x.count is None else str(x.count)
        ms = "" if x.ms is None else f"{x.ms} ms"
        out.append(f"  {x.status:<4} {text[0]:<52} {count:>7} {ms:>10}  {text[1]}".rstrip())
    out += ["", f"RESULT: {FAIL if n[FAIL] else WARN if n[WARN] else PASS} "
                f"({n[PASS]} pass, {n[WARN]} warn, {n[FAIL]} fail, {n[SKIP]} skipped)"]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ldap-user", help="also test AD sign-in, the level it gives and the finder (asks for a password)")
    args = ap.parse_args()
    password = getpass.getpass("AD password (used once, not stored): ") if args.ldap_user else ""
    print("Checking everything; with real systems this takes a few minutes.", file=sys.stderr)
    lines = asyncio.run(run(args.ldap_user, password))
    from app.leakcheck import load_denylist

    print(render(lines, load_denylist()))
    return 1 if any(x.status == FAIL for x in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
