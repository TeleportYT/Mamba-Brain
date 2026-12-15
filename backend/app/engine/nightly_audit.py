"""Right panel: 02:00 deep audit & improvement suggester.

Every check is a pure function over a read-only snapshot, so the audit is
reproducible and unit-testable. Findings are upserted by a stable key: a rerun
updates the existing suggestion instead of duplicating it, keeps a human's
Dismiss/Assign decision, and marks findings that disappeared as resolved.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.connectors.aci_apic import ApicClient, ApicFabric, site_key
from app.connectors.avi_lb import AviClient
from app.engine.runlog import rec
from app.events import get_bus
from app.models import AuditRun, DocChunk, Severity, Suggestion, SuggestionStatus

log = logging.getLogger("mamba.audit")


@dataclass
class Finding:
    key: str
    category: str
    severity: Severity
    title: str
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------- snapshot --- #
def _at(item: dict) -> str:
    return f"[{item['site']}] " if item.get("site") else ""


async def take_snapshot(apic: ApicClient | ApicFabric, avi: AviClient) -> dict[str, Any]:
    apic = ApicFabric.wrap(apic)
    contracts = await apic.contracts()
    return {
        "taken_at": datetime.now(UTC).isoformat(),
        "apic_sites": apic.sites,
        "nodes": {site_key(n["site"], n["dn"]): n for n in await apic.fabric_nodes()},
        "bds": {site_key(b["site"], b["dn"]): {"site": b["site"], **{k: b.get(k) for k in (
            "unicastRoute", "arpFlood", "unkMacUcastAct", "limitIpLearnToSubnets")}}
            for b in await apic.bridge_domains()},
        "epgs": {site_key(e["site"], e["dn"]): {"name": e["name"], "pcEnfPref": e.get("pcEnfPref"), "site": e["site"]}
                 for e in await apic.epgs()},
        "contracts": {site_key(c.site, c.dn): {"name": c.name, "tenant": c.tenant, "filters": c.filters, "site": c.site,
                                               "providers": sorted(c.providers), "consumers": sorted(c.consumers)}
                      for c in contracts},
        "apic_errors": dict(apic.errors),
        # "site" = the Avi controller, set only when there are several (as for APIC objects)
        "pools": {p.uuid: {"name": p.name, "members": p.members, "members_enabled": p.members_enabled,
                           "site": p.site} for p in await avi.pools()},
        "vs": {v.uuid: {"name": v.name, "vip": v.vip, "pool_ref": v.pool_ref, "site": v.site}
               for v in await avi.virtual_services()},
        "certs": {c.uuid: {"name": c.name, "cn": c.common_name, "days_left": c.days_left, "site": c.site}
                  for c in await avi.certificates()},
        "avi_errors": dict(getattr(avi, "errors", {}) or {}),  # read last: filled by the three reads above
    }


def _unread_keys(prev: dict, snap: dict, section: str):
    """Keys of `section` whose site was unreachable in either snapshot: their absence proves nothing."""
    if section == "pools":
        failed = bool(prev.get("avi_errors") or snap.get("avi_errors"))
        return (lambda key: True) if failed else (lambda key: False)
    errors = set(prev.get("apic_errors") or {}) | set(snap.get("apic_errors") or {})
    if not errors:
        return lambda key: False
    if len(set(prev.get("apic_sites") or []) | set(snap.get("apic_sites") or [])) <= 1:
        return lambda key: True  # one site: keys carry no site, and that site was not read
    heads = tuple(f"{site}:" for site in errors)
    return lambda key: key.startswith(heads)


def snapshot_incomplete(snap: dict) -> bool:
    return bool(snap.get("apic_errors") or snap.get("avi_errors"))


# --------------------------------------------------------------- checks --- #
def check_cert_expiry(snap: dict, warn_days: int) -> list[Finding]:
    out = []
    for uuid, c in snap["certs"].items():
        d = c["days_left"]
        if d is None or d > warn_days:
            continue
        sev = Severity.critical if d <= 14 else Severity.major
        out.append(Finding(f"cert:{uuid}", "cert_expiry", sev, f"{_at(c)}Avi cert {c['name']} expires in {d} days",
                           f"CN {c['cn']}. Standard requires renewal ≥45 days before expiry.", c))
    return out


def check_single_member_pools(snap: dict) -> list[Finding]:
    out = []
    for uuid, p in snap["pools"].items():
        if p["members_enabled"] < 2:
            vs = [v["name"] for v in snap["vs"].values() if v["pool_ref"].endswith("/" + uuid)]
            out.append(Finding(
                f"pool1:{uuid}", "single_member_pool", Severity.major,
                f"{_at(p)}Pool {p['name']} has {p['members_enabled']} enabled member(s)",
                f"No redundancy for {', '.join(vs) or 'its virtual services'}. "
                f"Configured members: {', '.join(p['members']) or 'none'}.", {**p, "virtual_services": vs}))
    return out


def check_contracts(snap: dict) -> list[Finding]:
    out = []
    by_sig: dict[tuple, list[str]] = defaultdict(list)
    for dn, c in snap["contracts"].items():
        if not c["providers"] or not c["consumers"]:
            missing = "provider" if not c["providers"] else "consumer"
            out.append(Finding(f"unused:{dn}", "unused_contract", Severity.warning,
                               f"{_at(c)}Contract {c['name']} has no {missing}",
                               "Unused contracts add policy-CAM noise and confuse audits. Confirm and remove "
                               "via change process.", {"dn": dn, **c}))
        if "default" in c["filters"] and c["tenant"] == "PROD":
            out.append(Finding(f"permitany:{dn}", "drift", Severity.major,
                               f"{_at(c)}Contract {c['name']} uses the permit-any 'default' filter",
                               "Violates DC Network Standards §2 (no permit-any in PROD).", {"dn": dn, **c}))
        # the same contract on another site is a stretched copy, not a shadow: compare within a site only
        sig = (c.get("site", ""), tuple(c["filters"]), tuple(c["providers"]), tuple(c["consumers"]))
        if c["providers"] and c["consumers"]:
            by_sig[sig].append(dn)
    for sig, dns in by_sig.items():
        if len(dns) > 1:
            names = [snap["contracts"][d]["name"] for d in dns]
            out.append(Finding(f"shadow:{'|'.join(sorted(dns))}", "shadowed_contract", Severity.warning,
                               f"{_at(snap['contracts'][dns[0]])}Contracts {', '.join(names)} are duplicates "
                               "(one shadows the other)",
                               f"Same filters {list(sig[1])} between the same EPGs. Removing one changes nothing "
                               "today but hides intent; keep one canonical contract.", {"contracts": dns}))
    return out


def check_bd_standards(snap: dict) -> list[Finding]:
    out = []
    for dn, b in snap["bds"].items():
        issues = []
        if b.get("arpFlood") == "yes":
            issues.append("ARP flooding enabled")
        if b.get("unkMacUcastAct") == "flood":
            issues.append("unknown unicast = flood")
        if b.get("limitIpLearnToSubnets") == "no":
            issues.append("Limit IP Learning to Subnet disabled")
        if issues:
            bd = dn.split("/BD-")[-1]
            out.append(Finding(f"bdstd:{dn}", "drift", Severity.warning, f"{_at(b)}{bd} deviates from BD standard",
                               "; ".join(issues) + ". See DC Network Standards §1.", {"dn": dn, **b}))
    return out


def check_fabric(snap: dict) -> list[Finding]:
    """Unreachable sites, inactive nodes, switch software that differs from the site majority,
    and ACI sites that run different releases."""
    from collections import Counter

    nodes = list(snap.get("nodes", {}).values())
    out = []
    for site, err in (snap.get("apic_errors") or {}).items():
        out.append(Finding(f"siteerr:{site}", "fabric", Severity.major, f"APIC site {site} could not be audited",
                           f"The nightly read of {site} failed: {err}. Nothing about this site was checked "
                           "tonight; fix reachability or credentials (secret/mamba/apic or apic/<site>).",
                           {"site": site, "error": err}))
    for n in nodes:
        if n.get("fabricSt") not in ("active", ""):
            out.append(Finding(f"nodestate:{site_key(n.get('site', ''), n['dn'])}", "fabric", Severity.major,
                               f"{_at(n)}{n['name']} (pod-{n['pod']}) is {n['fabricSt']}",
                               f"{n['role']} {n['model']} node-{n['id']} is not active in the fabric. If this is "
                               "planned (RMA, decommission) document it; otherwise investigate.", n))
    by_site: dict[str, list[dict]] = defaultdict(list)
    for n in nodes:
        by_site[n.get("site", "")].append(n)
    standard: dict[str, tuple[str, str]] = {}
    for site, ns in sorted(by_site.items()):
        switches = [n for n in ns if n.get("role") in ("leaf", "spine")]
        ctrl = [n for n in ns if n.get("role") == "controller"]
        if not switches:
            continue
        common, _ = Counter(n["version"] for n in switches).most_common(1)[0]
        apic_v = Counter(n["version"] for n in ctrl).most_common(1)[0][0] if ctrl else ""
        standard[site] = (apic_v, common)
        where = f"site {site}" if site else "fabric"
        for n in switches:
            if n["version"] != common:
                out.append(Finding(f"fw:{site_key(site, n['dn'])}:{n['version']}", "fabric", Severity.warning,
                                   f"{_at(n)}{n['name']} runs {n['version']}, {where} standard is {common}",
                                   "Mixed switch software outside an upgrade window causes feature/bug mismatches "
                                   "between pods. Plan the upgrade with a rollback image staged.", n))
    if len({v for v in standard.values()}) > 1:
        rel = "; ".join(f"{site}: APIC {a or '?'}, switches {sw}" for site, (a, sw) in sorted(standard.items()))
        out.append(Finding("sitever:" + "|".join(f"{k}={v[0]}/{v[1]}" for k, v in sorted(standard.items())),
                           "fabric", Severity.warning, "ACI sites run different software releases",
                           f"{rel}. Policies stretched between sites (and any Multi-Site Orchestrator) behave the "
                           "same only on matching releases; align the sites or document the supported mix.",
                           {"sites": {k: {"apic": v[0], "switches": v[1]} for k, v in standard.items()}}))
    return out


def _same(a: dict | None, b: dict | None) -> bool:
    """Equal apart from the "site" label (Avi entries gained it in 0.3.2; that alone is not a change)."""
    if a is None or b is None:
        return a is b
    return {k: v for k, v in a.items() if k != "site"} == {k: v for k, v in b.items() if k != "site"}


def check_drift(prev: dict | None, snap: dict) -> list[Finding]:
    """Config that changed since the previous nightly snapshot."""
    if not prev:
        return []
    out = []
    for section in ("bds", "contracts", "pools"):
        before, after = prev.get(section, {}), snap.get(section, {})
        unread = _unread_keys(prev, snap, section)
        for key in sorted(set(before) | set(after)):
            if _same(before.get(key), after.get(key)) or unread(key):
                continue
            name = (after.get(key) or before.get(key) or {}).get("name", key)
            change = "added" if key not in before else "removed" if key not in after else "modified"
            out.append(Finding(f"drift:{section}:{key}:{snap['taken_at'][:10]}", "drift", Severity.info,
                               f"{section[:-1].upper()} {name} {change} since last audit",
                               "Verify there is a change record and that docs were updated.",
                               {"before": before.get(key), "after": after.get(key)}))
    return out


async def check_missing_docs(session: AsyncSession, snap: dict, max_findings: int = 200) -> list[Finding]:
    """Objects that appear nowhere in the indexed knowledge base.

    One pass over the corpus instead of a query per object: a production fabric has thousands of EPGs.
    Reports at most `max_findings` (the rest are summarised in one finding)."""
    names = sorted({("vs", v["name"]) for v in snap["vs"].values()}
                   | {("epg", e["name"]) for e in snap["epgs"].values()})
    corpus_words: set[str] = set()
    rows = (await session.exec(select(DocChunk.text))).all()
    for text in rows:
        for tok in re.findall(r"[\w.-]+", (text or "").lower()):
            corpus_words.add(tok)
            corpus_words.add(tok.strip(".-"))  # "EPG_WEB." at the end of a sentence
    corpus = None  # lazily built for names that are not single tokens
    out = []
    missing = []
    for kind, name in names:
        low = name.lower()
        if low in corpus_words:
            continue
        if not re.fullmatch(r"[\w.-]+", low):
            corpus = corpus if corpus is not None else "\n".join(t.lower() for t in rows if t)
            if low in corpus:
                continue
        missing.append((kind, name))
    for kind, name in missing[:max_findings]:
        out.append(Finding(f"nodoc:{kind}:{name}", "missing_docs", Severity.warning,
                           f"No documentation mentions {kind.upper()} {name}",
                           "Standards require a runbook for every VS and an HLD entry for every EPG.",
                           {"kind": kind, "name": name}))
    if len(missing) > max_findings:
        out.append(Finding("nodoc:more", "missing_docs", Severity.info,
                           f"{len(missing) - max_findings} more objects have no documentation",
                           "Only the first ones are listed individually; document by tenant or app profile.",
                           {"count": len(missing)}))
    return out

# ------------------------------------------------------------------ run --- #
async def run_audit(session: AsyncSession, apic: ApicClient | ApicFabric | None = None,
                    avi: AviClient | None = None) -> AuditRun:
    s = get_settings()
    apic = ApicFabric.wrap(apic)
    avi = avi or AviClient.from_settings()
    run = AuditRun()
    session.add(run)
    await session.commit()
    await get_bus().publish("audit.started", {"run_id": run.id})
    try:
        prev = (await session.exec(select(AuditRun).where(AuditRun.status == "ok")
                                   .order_by(AuditRun.id.desc()))).first()  # type: ignore[union-attr]
        r = rec()
        with r.timed("Take a read-only snapshot of APIC and Avi") as st:
            snap = await take_snapshot(apic, avi)
            st["detail"] = (f"{len(snap['apic_sites']) or 1} APIC site(s): {len(snap['nodes'])} nodes, "
                            f"{len(snap['bds'])} BDs, {len(snap['epgs'])} EPGs, {len(snap['contracts'])} contracts; "
                            f"Avi: {len(snap['vs'])} virtual services, {len(snap['pools'])} pools, "
                            f"{len(snap['certs'])} certificates")
            st["count"] = len(snap["nodes"]) + len(snap["bds"]) + len(snap["epgs"]) + len(snap["contracts"]) \
                + len(snap["vs"]) + len(snap["pools"]) + len(snap["certs"])
        checks = [
            (f"Certificates expiring within {s.cert_expiry_warn_days} days",
             lambda: check_cert_expiry(snap, s.cert_expiry_warn_days)),
            ("Pools without redundancy (fewer than 2 enabled members)", lambda: check_single_member_pools(snap)),
            ("Fabric health: unreachable sites, inactive nodes, mixed software", lambda: check_fabric(snap)),
            ("Contracts: unused, permit-any in PROD, duplicates", lambda: check_contracts(snap)),
            ("Bridge domains against the BD standard", lambda: check_bd_standards(snap)),
            ("Config drift since the previous audit" + ("" if prev else " (first audit: nothing to compare)"),
             lambda: check_drift(prev.snapshot if prev else None, snap)),
        ]
        findings: list[Finding] = []
        for name, fn in checks:
            with r.timed(name) as st:
                got = fn()
                st["count"] = len(got)
            findings += got
        with r.timed("Objects no document mentions (knowledge base)") as st:
            got = await check_missing_docs(session, snap)
            st["count"] = len(got)
        findings += got
        before = await suggestion_states(session, lambda c: not c.startswith("insight_"))
        incomplete = snapshot_incomplete(snap)
        await _upsert(session, findings, run.id, resolve_missing=not incomplete)
        if incomplete:
            r.step("Earlier findings kept open: a site could not be read",
                   "; ".join(f"{k}: {v}" for k, v in {**snap.get("apic_errors", {}),
                                                     **snap.get("avi_errors", {})}.items()), ok=False)
        await record_suggestion_findings(session, findings, before)
        run.snapshot, run.findings, run.status = snap, len(findings), "ok"
    except Exception as exc:
        log.exception("audit failed")
        run.status = f"error: {exc}"[:200]
    run.finished_at = datetime.now(UTC)
    session.add(run)
    await session.commit()
    await get_bus().publish("audit.finished", {"run_id": run.id, "findings": run.findings, "status": run.status})
    return run


async def _upsert(session: AsyncSession, findings: list[Finding], run_id: int | None,
                  *, resolve_missing: bool = True) -> None:
    """Store the findings. With `resolve_missing`, a finding not found again is marked resolved; that is
    skipped when a site could not be read (its findings would vanish only because nothing was read, and an
    assigned or investigating finding would lose its state)."""
    now = datetime.now(UTC)
    # insight_* suggestions belong to the hourly proactive insights (app/engine/insights.py)
    existing = {x.key: x for x in (await session.exec(select(Suggestion))).all()
                if not x.category.startswith("insight_")}
    keys = set()
    for f in findings:
        keys.add(f.key)
        row = existing.get(f.key)
        if row is None:
            row = Suggestion(key=f.key, category=f.category, severity=f.severity, title=f.title)
        elif row.status == SuggestionStatus.resolved:
            row.status = SuggestionStatus.open  # came back
        row.title, row.detail, row.severity = f.title, f.detail, f.severity
        row.evidence = _plain(asdict(f)["evidence"])
        row.audit_run_id, row.updated_at = run_id, now
        session.add(row)
    for key, row in existing.items():
        if resolve_missing and key not in keys and row.status in (SuggestionStatus.open, SuggestionStatus.investigating,
                                              SuggestionStatus.assigned):
            row.status, row.updated_at = SuggestionStatus.resolved, now
            session.add(row)
    await session.commit()


def _plain(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, datetime):
        return v.isoformat()
    return v


async def suggestion_states(session: AsyncSession, keep) -> dict[str, str]:
    return {x.key: str(x.status) for x in (await session.exec(select(Suggestion))).all() if keep(x.category)}


async def record_suggestion_findings(session: AsyncSession, findings: list[Finding], before: dict[str, str]) -> None:
    """Note each finding on the current job run with what changed and a link to its suggestion."""
    from app.engine.runlog import rec

    r = rec()
    keys = {f.key for f in findings}
    after = {x.key: x for x in (await session.exec(select(Suggestion))).all() if x.key in keys or x.key in before}
    r.stats["resolved"] = sum(1 for k, st in before.items() if k not in keys and k in after
                              and st != str(SuggestionStatus.resolved)
                              and after[k].status == SuggestionStatus.resolved)
    sev = {"critical": 0, "major": 1, "minor": 2, "warning": 3, "info": 4}
    for f in sorted(findings, key=lambda f: (sev.get(str(f.severity), 9), f.category, f.title)):
        prev, row = before.get(f.key), after.get(f.key)
        status = str(row.status) if row else ""
        change = ("new" if prev is None else "came back" if prev == str(SuggestionStatus.resolved)
                  else f"still {status}" if status else "still open")
        ev = f.evidence or {}
        obj = str(ev.get("name") or ev.get("dn") or ev.get("cn") or "")
        r.finding(severity=str(f.severity), title=f.title, object=obj, site=str(ev.get("site") or ""),
                  category=f.category, change=change, detail=f.detail, evidence=_plain(ev),
                  link={"kind": "suggestion", "id": row.id, "status": status} if row else None)
