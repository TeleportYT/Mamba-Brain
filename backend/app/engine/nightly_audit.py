"""Right panel: 02:00 deep audit & improvement suggester.

Every check is a pure function over a read-only snapshot, so the audit is
reproducible and unit-testable. Findings are upserted by a stable key: a rerun
updates the existing suggestion instead of duplicating it, keeps a human's
Dismiss/Assign decision, and marks findings that disappeared as resolved.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.connectors.aci_apic import ApicClient
from app.connectors.avi_lb import AviClient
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
async def take_snapshot(apic: ApicClient, avi: AviClient) -> dict[str, Any]:
    contracts = await apic.contracts()
    return {
        "taken_at": datetime.now(UTC).isoformat(),
        "nodes": {n["dn"]: n for n in await apic.fabric_nodes()},
        "bds": {b["dn"]: {k: b.get(k) for k in ("unicastRoute", "arpFlood", "unkMacUcastAct",
                                                 "limitIpLearnToSubnets")} for b in await apic.bridge_domains()},
        "epgs": {e["dn"]: {"name": e["name"], "pcEnfPref": e.get("pcEnfPref")} for e in await apic.epgs()},
        "contracts": {c.dn: {"name": c.name, "tenant": c.tenant, "filters": c.filters,
                             "providers": sorted(c.providers), "consumers": sorted(c.consumers)} for c in contracts},
        "pools": {p.uuid: {"name": p.name, "members": p.members, "members_enabled": p.members_enabled}
                  for p in await avi.pools()},
        "vs": {v.uuid: {"name": v.name, "vip": v.vip, "pool_ref": v.pool_ref} for v in await avi.virtual_services()},
        "certs": {c.uuid: {"name": c.name, "cn": c.common_name, "days_left": c.days_left}
                  for c in await avi.certificates()},
    }


# --------------------------------------------------------------- checks --- #
def check_cert_expiry(snap: dict, warn_days: int) -> list[Finding]:
    out = []
    for uuid, c in snap["certs"].items():
        d = c["days_left"]
        if d is None or d > warn_days:
            continue
        sev = Severity.critical if d <= 14 else Severity.major
        out.append(Finding(f"cert:{uuid}", "cert_expiry", sev, f"Avi cert {c['name']} expires in {d} days",
                           f"CN {c['cn']}. Standard requires renewal ≥45 days before expiry.", c))
    return out


def check_single_member_pools(snap: dict) -> list[Finding]:
    out = []
    for uuid, p in snap["pools"].items():
        if p["members_enabled"] < 2:
            vs = [v["name"] for v in snap["vs"].values() if v["pool_ref"].endswith(uuid)]
            out.append(Finding(
                f"pool1:{uuid}", "single_member_pool", Severity.major,
                f"Pool {p['name']} has {p['members_enabled']} enabled member(s)",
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
                               f"Contract {c['name']} has no {missing}",
                               "Unused contracts add policy-CAM noise and confuse audits. Confirm and remove "
                               "via change process.", {"dn": dn, **c}))
        if "default" in c["filters"] and c["tenant"] == "PROD":
            out.append(Finding(f"permitany:{dn}", "drift", Severity.major,
                               f"Contract {c['name']} uses the permit-any 'default' filter",
                               "Violates DC Network Standards §2 (no permit-any in PROD).", {"dn": dn, **c}))
        sig = (tuple(c["filters"]), tuple(c["providers"]), tuple(c["consumers"]))
        if c["providers"] and c["consumers"]:
            by_sig[sig].append(dn)
    for sig, dns in by_sig.items():
        if len(dns) > 1:
            names = [snap["contracts"][d]["name"] for d in dns]
            out.append(Finding(f"shadow:{'|'.join(sorted(dns))}", "shadowed_contract", Severity.warning,
                               f"Contracts {', '.join(names)} are duplicates (one shadows the other)",
                               f"Same filters {list(sig[0])} between the same EPGs. Removing one changes nothing "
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
            out.append(Finding(f"bdstd:{dn}", "drift", Severity.warning, f"{bd} deviates from BD standard",
                               "; ".join(issues) + ". See DC Network Standards §1.", {"dn": dn, **b}))
    return out


def check_fabric(snap: dict) -> list[Finding]:
    """Inactive nodes and switch software that differs from the fabric majority."""
    from collections import Counter

    nodes = list(snap.get("nodes", {}).values())
    out = []
    for n in nodes:
        if n.get("fabricSt") not in ("active", ""):
            out.append(Finding(f"nodestate:{n['dn']}", "fabric", Severity.major,
                               f"{n['name']} (pod-{n['pod']}) is {n['fabricSt']}",
                               f"{n['role']} {n['model']} node-{n['id']} is not active in the fabric. If this is "
                               "planned (RMA, decommission) document it; otherwise investigate.", n))
    switches = [n for n in nodes if n.get("role") in ("leaf", "spine")]
    if switches:
        common, _ = Counter(n["version"] for n in switches).most_common(1)[0]
        for n in switches:
            if n["version"] != common:
                out.append(Finding(f"fw:{n['dn']}:{n['version']}", "fabric", Severity.warning,
                                   f"{n['name']} runs {n['version']}, fabric standard is {common}",
                                   "Mixed switch software outside an upgrade window causes feature/bug mismatches "
                                   "between pods. Plan the upgrade with a rollback image staged.", n))
    return out


def check_drift(prev: dict | None, snap: dict) -> list[Finding]:
    """Config that changed since the previous nightly snapshot."""
    if not prev:
        return []
    out = []
    for section in ("bds", "contracts", "pools"):
        before, after = prev.get(section, {}), snap.get(section, {})
        for key in sorted(set(before) | set(after)):
            if before.get(key) == after.get(key):
                continue
            name = (after.get(key) or before.get(key) or {}).get("name", key)
            change = "added" if key not in before else "removed" if key not in after else "modified"
            out.append(Finding(f"drift:{section}:{key}:{snap['taken_at'][:10]}", "drift", Severity.info,
                               f"{section[:-1].upper()} {name} {change} since last audit",
                               "Verify there is a change record and that docs were updated.",
                               {"before": before.get(key), "after": after.get(key)}))
    return out


async def check_missing_docs(session: AsyncSession, snap: dict) -> list[Finding]:
    """Objects that appear nowhere in the indexed knowledge base."""
    names = [("vs", v["name"]) for v in snap["vs"].values()] + [("epg", e["name"]) for e in snap["epgs"].values()]
    out = []
    for kind, name in names:
        n = (await session.exec(
            select(func.count()).select_from(DocChunk).where(func.lower(DocChunk.text).contains(name.lower()))
        )).one()
        if n == 0:
            out.append(Finding(f"nodoc:{kind}:{name}", "missing_docs", Severity.warning,
                               f"No documentation mentions {kind.upper()} {name}",
                               "Standards require a runbook for every VS and an HLD entry for every EPG.",
                               {"kind": kind, "name": name}))
    return out


# ------------------------------------------------------------------ run --- #
async def run_audit(session: AsyncSession, apic: ApicClient | None = None, avi: AviClient | None = None) -> AuditRun:
    s = get_settings()
    apic = apic or ApicClient.from_settings()
    avi = avi or AviClient.from_settings()
    run = AuditRun()
    session.add(run)
    await session.commit()
    await get_bus().publish("audit.started", {"run_id": run.id})
    try:
        prev = (await session.exec(select(AuditRun).where(AuditRun.status == "ok")
                                   .order_by(AuditRun.id.desc()))).first()  # type: ignore[union-attr]
        snap = await take_snapshot(apic, avi)
        findings = (check_cert_expiry(snap, s.cert_expiry_warn_days) + check_single_member_pools(snap)
                    + check_fabric(snap)
                    + check_contracts(snap) + check_bd_standards(snap)
                    + check_drift(prev.snapshot if prev else None, snap)
                    + await check_missing_docs(session, snap))
        await _upsert(session, findings, run.id)
        run.snapshot, run.findings, run.status = snap, len(findings), "ok"
    except Exception as exc:
        log.exception("audit failed")
        run.status = f"error: {exc}"[:200]
    run.finished_at = datetime.now(UTC)
    session.add(run)
    await session.commit()
    await get_bus().publish("audit.finished", {"run_id": run.id, "findings": run.findings, "status": run.status})
    return run


async def _upsert(session: AsyncSession, findings: list[Finding], run_id: int | None) -> None:
    now = datetime.now(UTC)
    existing = {x.key: x for x in (await session.exec(select(Suggestion))).all()}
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
        if key not in keys and row.status in (SuggestionStatus.open, SuggestionStatus.investigating,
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
