"""On-prem self-check: run INSIDE the air-gapped environment after install.

    docker compose run --rm backend python -m app.selfcheck [--ldap-user CORP\\me] [--json out.json]

It proves three things without changing anything anywhere:
  1. every dependency is reachable (OpenBao, Postgres+pgvector, Redis, LLM, embedder, APIC, Avi, Grafana, SMB, AD);
  2. every service account is READ-ONLY, by reading its own role definition
     (APIC aaaUserRole privType, Avi role privileges, Grafana permissions, OpenBao write denied);
  3. nothing needs the internet (models load with HF offline mode on).
Exit code is non-zero if any check FAILs. WARN means "works, but look at it".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from app.config import get_llm, get_secrets, get_settings  # noqa: E402

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
WRITE_WORDS = (":write", ":create", ":delete", "admin", ":set", "provisioning")


@dataclass
class Result:
    name: str
    status: str
    detail: str
    ms: int = 0
    data: dict[str, Any] = field(default_factory=dict)


async def _timed(name: str, coro) -> Result:
    t = time.perf_counter()
    try:
        status, detail, data = await coro
    except Exception as exc:  # every check must report, never crash the run
        status, detail, data = FAIL, f"{type(exc).__name__}: {exc}"[:400], {}
    return Result(name, status, detail, int((time.perf_counter() - t) * 1000), data)


# ---------------------------------------------------------------- platform -- #
async def check_tls_bundle():
    s = get_settings()
    if not os.path.isfile(s.ca_bundle):
        return WARN, f"no CA bundle at {s.ca_bundle}; using system CAs (internal certs will likely fail)", {}
    import ssl

    ctx = ssl.create_default_context(cafile=s.ca_bundle)
    return PASS, f"{len(ctx.get_ca_certs())} CA cert(s) loaded from {s.ca_bundle}", {}


async def check_openbao():
    import hvac

    sec = get_secrets()
    if not sec.available:
        return FAIL, f"AppRole files missing in {sec.approle_dir}", {}
    present = {}
    for name in ("platform", "apic", "avi", "grafana", "smb", "ldap", "llm"):
        try:
            present[name] = sorted(k for k in sec.read(name) if k != "placeholder")
        except Exception:
            present[name] = None
    try:
        sec._client.secrets.kv.v2.create_or_update_secret(  # type: ignore[union-attr]
            path="mamba/selfcheck-probe", secret={"x": "1"}, mount_point="secret")
        return FAIL, "AppRole token could WRITE to OpenBao; policy is not read-only", present
    except hvac.exceptions.Forbidden:
        pass
    from app import sites

    for cfg in sites.current("apic") + sites.current("avi"):  # per-site logins (Sites page or bao-put.sh)
        st = sites.credential_status(cfg)
        present[f"{cfg.kind}:{cfg.name}"] = [st["path"]] if st["set"] else None
        if st["set"]:
            present[cfg.kind] = present.get(cfg.kind) or [f"per-site: {cfg.name}"]
    missing = [n for n in ("apic", "avi", "grafana", "smb") if not present.get(n)]
    if missing:
        return WARN, f"read OK, write denied; no credentials loaded yet for: {', '.join(missing)}", present
    return PASS, "AppRole login OK, secrets readable, write denied outside secret/mamba/sites", present


async def check_postgres():
    from sqlalchemy import text

    from app.db import get_engine

    async with get_engine().connect() as c:
        v = (await c.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))).scalar()
        pg = (await c.execute(text("SHOW server_version"))).scalar()
    if not v:
        return FAIL, f"Postgres {pg} reachable but pgvector extension is not installed", {}
    return PASS, f"Postgres {pg}, pgvector {v}", {}


async def check_redis():
    import redis.asyncio as aioredis

    r = aioredis.from_url(get_settings().redis_url)
    try:
        await r.ping()
        info = await r.info("server")
    finally:
        await r.aclose()
    return PASS, f"Redis {info.get('redis_version')}", {}


async def check_embedder():
    s = get_settings()
    if s.embedder == "hash":
        return WARN, "MAMBA_EMBEDDER=hash (dev fallback). Set bge-m3 for real Hebrew/English retrieval", {}
    from app.ingestion.embedder import BgeM3Embedder

    t = time.perf_counter()
    e = await asyncio.to_thread(BgeM3Embedder, s.embedder_path, s.embedder_device)
    load_s = time.perf_counter() - t
    he, en, other = await asyncio.to_thread(e.embed, [
        "שינוי בחוזה דורש תוכנית חזרה", "A contract change requires a rollback plan", "The cafeteria opens at noon"])
    sim = sum(a * b for a, b in zip(he, en, strict=True))
    unrelated = sum(a * b for a, b in zip(he, other, strict=True))
    data = {"load_s": round(load_s, 1), "he_en_similarity": round(sim, 3), "unrelated": round(unrelated, 3)}
    if sim <= unrelated:
        return FAIL, "bge-m3 loaded but cross-lingual retrieval looks broken", data
    return PASS, f"bge-m3 loaded offline in {load_s:.1f}s; he↔en sim {sim:.2f} vs unrelated {unrelated:.2f}", data


async def check_docling():
    from app.ingestion import docling_parser
    from app.ingestion.pdfgen import sample_pdf

    ok, why = docling_parser.status()
    if not ok:
        bad = get_settings().docling == "on"
        return (FAIL if bad else WARN), f"{why}; PDFs use the built-in text-layer parser", {}
    t = time.perf_counter()
    doc = await asyncio.to_thread(docling_parser.parse, sample_pdf(), "selfcheck.pdf")
    took = time.perf_counter() - t
    tables = sum(bool(s.meta.get("table")) for s in doc.sections)
    data = {"seconds": round(took, 1), "sections": len(doc.sections), "tables": tables}
    if "10.10.1.102" not in doc.full_text:
        return FAIL, "Docling ran but lost the sample's text", data
    if not tables:
        return WARN, f"Docling parsed the sample in {took:.1f}s but found no table (TableFormer model?)", data
    return PASS, f"{why}; sample PDF in {took:.1f}s, {tables} table(s) kept", data


async def check_llm():
    from app.config import ChatMessage

    llm = get_llm()
    if llm.provider == "stub":
        return WARN, "MAMBA_LLM_PROVIDER=stub: answers are placeholders", {}
    if not get_settings().llm_base_url:
        return FAIL, "not configured: set MAMBA_LLM_BASE_URL (the LiteLLM proxy, with /v1) in .env", {}
    h = await llm.health()
    if not h["ok"]:
        return FAIL, f"server up but model '{llm.model}' not served; served: {h['models']}", h
    fast = get_llm("fast")
    if fast.model != llm.model and fast.model not in h["models"]:
        return FAIL, f"MAMBA_LLM_FAST_MODEL '{fast.model}' not served; served: {h['models']}", h
    t = time.perf_counter()
    out = await llm.complete([ChatMessage("user", 'Reply with JSON {"ok": true} only.')], json_mode=True)
    json.loads(out)
    he = await llm.complete([ChatMessage("user", "ענה במילה אחת: מה צבע השמיים?")])
    return PASS, f"{llm.model} answering ({time.perf_counter() - t:.1f}s), JSON mode OK, Hebrew reply: {he[:30]!r}", h


# ------------------------------------------------------------ infrastructure #
async def check_apic(apic=None, username: str | None = None, site: str | None = None):
    from app.connectors.aci_apic import ApicClient, apic_credentials, configured_sites

    s = get_settings()
    if s.demo_mode and apic is None:
        return SKIP, "demo mode (fixtures)", {}
    sites = dict(configured_sites())
    site = site or next(iter(sites))
    apic = apic or ApicClient.for_site(site, sites[site])
    username = username or apic_credentials(site)["username"]
    try:
        health = await apic.fabric_health()
        data = await apic._c.get_json(f"/api/node/mo/uni/userext/user-{username}.json",
                                      {"rsp-subtree": "full", "rsp-subtree-class": "aaaUserDomain,aaaUserRole"})
    finally:
        await apic.aclose()
    roles = []

    def walk(node: dict):
        for cls, body in node.items():
            if cls == "aaaUserRole":
                roles.append(body["attributes"])
            for ch in body.get("children", []):
                walk(ch)

    for item in data.get("imdata", []):
        walk(item)
    writable = [f"{r['name']}={r['privType']}" for r in roles if r.get("privType") != "readPriv"]
    d = {"fabric_health": health, "roles": roles}
    if not roles and not data.get("imdata"):
        # A user restricted to a security domain (not "all") gets totalCount 0 for its own user object.
        d["hint"] = ("Normal for a user restricted to a security domain: APIC hides uni/userext from it. "
                     "Have an APIC admin confirm the user's roles are all read-only (Admin > AAA > Users), "
                     "then treat this row as OK.")
        return WARN, ("signed GET works; own user object not visible (security-domain restricted user), "
                      "so read-only can't be self-proven. An APIC admin can confirm the roles"), d
    if not roles:
        return WARN, "signed GET works, but could not read own aaaUserRole to prove read-only", d
    if writable:
        return FAIL, f"APIC user has WRITE privileges: {', '.join(writable)}", d
    return PASS, f"cert-signed GET OK; {len(roles)} role(s), all readPriv; fabric health {health}", d


async def check_avi(avi=None, username: str | None = None):
    """Every Avi site: VS read works and the login's roles carry no WRITE_ACCESS."""
    from app.connectors.avi_lb import AviClient, AviFleet

    s = get_settings()
    if s.demo_mode and avi is None:
        return SKIP, "demo mode (fixtures)", {}
    avi = avi or AviClient.from_settings()
    clients = avi.clients if isinstance(avi, AviFleet) else [avi]
    errors = dict(getattr(avi, "errors", {}) or {})
    results = []
    try:
        for c in clients:
            try:
                results.append((c.site, *await _check_avi_one(c, username)))
            except Exception as exc:
                errors[c.site or "main"] = f"{type(exc).__name__}: {exc}"[:200]
    finally:
        await avi.aclose()
    if not results and errors:
        raise RuntimeError("; ".join(f"{k}: {v}" for k, v in errors.items()))
    if len(results) == 1 and not errors:
        return results[0][1:]
    worst = FAIL if errors or any(r[1] == FAIL for r in results) else WARN if any(r[1] == WARN for r in results) \
        else PASS
    msg = "; ".join([f"{site}: {m}" for site, _, m, _ in results] + [f"{k}: {v}" for k, v in errors.items()])
    return worst, msg, {"sites": {site: d for site, _, _, d in results}, "errors": errors}


async def _check_avi_one(avi, username: str | None):
    from app import sites

    if username is None:
        cfg = sites.get("avi", avi.site) if avi.site else None
        username = sites.credentials(cfg)["username"] if cfg else get_secrets().read("avi")["username"]
    vs = await avi.virtual_services()
    users = await avi._c.get_json("/api/user", {"username": username})
    privileges = []
    for acc in (users.get("results") or [{}])[0].get("access", []):
        ref = acc.get("role_ref", "")
        path = "/api/role/" + ref.rstrip("/").rsplit("/role/", 1)[-1].split("#")[0]
        role = await avi._c.get_json(path)
        privileges += [(role.get("name"), p.get("resource"), p.get("type")) for p in role.get("privileges", [])]
    writable = [f"{r}:{res}" for r, res, t in privileges if t == "WRITE_ACCESS"]
    d = {"virtual_services": len(vs), "roles": sorted({p[0] for p in privileges})}
    if not privileges:
        return WARN, f"{len(vs)} VS read OK; could not read own role to prove read-only", d
    if writable:
        return FAIL, f"Avi user has WRITE_ACCESS on {len(writable)} resource(s), e.g. {writable[:3]}", d
    return PASS, f"{len(vs)} VS read (paged); role(s) {d['roles']} have no WRITE_ACCESS", d


async def check_grafana(g=None):
    from app.connectors.grafana import GrafanaClient

    s = get_settings()
    if s.demo_mode and g is None:
        return SKIP, "demo mode (fixtures)", {}
    if g is None and not s.grafana_url:
        return SKIP, "not configured (MAMBA_GRAFANA_URL is empty)", {}
    g = g or GrafanaClient.from_settings()
    try:
        alerts = await g.active_alerts()
        perms = await g._c.get_json("/api/access-control/user/permissions")
    finally:
        await g.aclose()
    risky = sorted(a for a in perms if any(w in a for w in WRITE_WORDS))
    d = {"active_alerts": len(alerts), "permissions": sorted(perms)}
    if risky:
        return FAIL, f"Grafana login has write-capable permissions: {risky[:5]}", d
    return PASS, f"{len(alerts)} active alert(s) read; login has {len(perms)} read-only permission(s)", d


async def check_ndo():
    from app.connectors import ndo
    from app.connectors.aci_apic import configured_sites

    s = get_settings()
    if not s.ndo_url:
        return SKIP, "MAMBA_NDO_URL not set (NDO not used)", {}
    n = ndo.NdoClient.from_settings()
    try:
        sites = await n.sites()
        objs = await n.objects()
    finally:
        await n.aclose()
    apic = {name.lower() for name, _ in configured_sites()}
    unknown = sorted(x for x in set(sites.values()) if x.lower() not in apic)
    d = {"sites": len(sites), "objects": len(objs), "unmapped_sites": unknown}
    if unknown:
        return WARN, (f"NDO sites not in MAMBA_APIC_SITES: {unknown} (set MAMBA_NDO_SITE_MAP); "
                      f"{len(objs)} template object(s) read"), d
    return PASS, f"{len(sites)} site(s), {len(objs)} template object(s) read with the API key (GET only)", d


async def check_integrations():
    """Config-only integrations: every file parses, and each one answers a GET with its credentials."""
    from app import integrations
    from app.integrations import rest

    specs, errors = integrations.rest_specs()
    if not specs and not errors:
        return SKIP, f"no integration files in {get_settings().integrations_dir}", {}
    ok, bad = [], list(errors)
    for spec in specs:
        if spec.name in integrations.disabled():
            continue
        ep = next((e for e in spec.endpoints if all(not p.required or p.name in e.contract_params
                                                     for p in e.params)), None)
        if ep is None:
            ok.append(f"{spec.name} (no parameter-free endpoint to test)")
            continue
        c = rest.client_for(spec)
        try:
            total, _ = await rest.query(c, ep, ep.contract_params)
            ok.append(f"{spec.name}.{ep.name}: {total} row(s)")
        except Exception as exc:
            bad.append(f"{spec.name}.{ep.name}: {type(exc).__name__}")
        finally:
            await c.aclose()
    d = {"loaded": [s.name for s in specs], "ok": ok, "problems": bad}
    if bad:
        return (FAIL if not ok else WARN), "; ".join(bad)[:400], d
    return PASS, f"{len(specs)} integration(s) answer read-only: " + "; ".join(ok)[:300], d


async def check_smb():
    """The document sources on the Sources page (or the .env share before the page has its rows): each one can be
    listed and a file read with a read-only open. Counts only."""
    from app.ingestion.smb_watcher import default_source

    if get_settings().demo_mode:
        return SKIP, "demo mode (bundled sample docs)", {}
    try:
        from app import knowledge_sources as ks
        from app.db import session_scope

        async with session_scope() as s:
            rows = await ks.load_rows(s)
    except Exception:
        rows = None
    if rows is None:
        srcs = [("share", await asyncio.to_thread(default_source))]
    else:
        srcs = []
        for r in rows:
            if not r.enabled:
                continue
            try:
                srcs.append((r.name, await asyncio.to_thread(ks.make_source, r)))
            except Exception as exc:
                return FAIL, f"{r.name}: {ks._explain(exc)}"[:400], {}
    notes, worst = [], PASS
    for name, src in srcs:
        if hasattr(src, "aprepare"):
            await src.aprepare()
        files = []
        for fi in src.walk():
            files.append(fi)
            if len(files) >= 200:
                break
        if not files:
            worst = WARN
            notes.append(f"{name}: reachable, nothing to read in the chosen folders")
        else:
            reader = src.aread if hasattr(src, "aread") else (lambda p, src=src: asyncio.to_thread(src.read, p))
            sample = await reader(files[0].path)
            notes.append(f"{name}: listed {len(files)}{'+' if len(files) == 200 else ''}, read {len(sample)} bytes")
        if hasattr(src, "close"):
            src.close()
        if hasattr(src, "aclose"):
            await src.aclose()
    return worst, "; ".join(notes)[:400] or "no sources enabled", {}


async def check_ldap(user: str | None):
    import ssl

    from ldap3 import Server, Tls

    s = get_settings()
    if s.effective_auth_mode == "demo":
        return WARN, "MAMBA_AUTH_MODE=demo: anyone can log in with the demo password", {}
    if not s.ldap_url:
        return FAIL, "not configured: set MAMBA_LDAP_URL (ldaps://<dc>:636) in .env, nobody can sign in", {}
    if not (s.ldap_admin_group or "").strip():
        return FAIL, "MAMBA_LDAP_ADMIN_GROUP is empty: nobody can be an admin (use an existing AD group)", {}
    ca = s.tls_verify()
    srv = Server(s.ldap_url, use_ssl=s.ldap_url.startswith("ldaps"), connect_timeout=5,
                 tls=Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=ca if isinstance(ca, str) else None))
    if not user:
        from ldap3 import Connection

        c = Connection(srv)
        await asyncio.to_thread(c.open)
        c.unbind()
        return PASS, f"TLS connection to {s.ldap_url} OK (pass --ldap-user to test a login + group mapping)", {}
    import getpass

    from app.auth.ad_ldap import _ldap_authenticate_sync, db_rules

    p = await asyncio.to_thread(_ldap_authenticate_sync, user, getpass.getpass(f"AD password for {user}: "),
                                await db_rules())
    return PASS, f"login OK as {p.username}, role={p.role}", {}


async def check_egress():
    """Opt-in: confirm the host really is air-gapped (expects failure)."""
    import socket

    def probe():
        try:
            socket.create_connection(("huggingface.co", 443), timeout=3).close()
            return True
        except OSError:
            return False

    if await asyncio.to_thread(probe):
        return WARN, "internet IS reachable from this container (not air-gapped)", {}
    return PASS, "no internet egress (as expected)", {}


def _apic_checks() -> list[tuple[str, Any]]:
    """One row per ACI site (APIC cluster); a single unnamed row when only one is configured."""
    from app.connectors.aci_apic import configured_sites

    sites = configured_sites()
    if get_settings().demo_mode or len(sites) == 1:
        return [("apic", check_apic())]
    return [(f"apic:{name}", check_apic(site=name)) for name, _ in sites]


async def run(args) -> list[Result]:
    try:  # the Sites page's sites, not .env (the page is the source of truth after the first start)
        from app import sites

        await sites.refresh()
    except Exception as exc:
        print(f"sites table not readable ({exc}); using the sites in .env", file=sys.stderr)
    checks = [("tls-ca-bundle", check_tls_bundle()), ("openbao", check_openbao()), ("postgres", check_postgres()),
              ("redis", check_redis()), ("embedder", check_embedder()),
              ("docling", check_docling()), ("llm", check_llm()),
              *_apic_checks(), ("avi", check_avi()), ("grafana", check_grafana()), ("ndo", check_ndo()),
              ("integrations", check_integrations()), ("smb", check_smb()),
              ("ldap", check_ldap(args.ldap_user))]
    if args.check_egress:
        checks.append(("egress", check_egress()))
    return [await _timed(n, c) for n, c in checks]


COLORS = {PASS: "\033[32m", WARN: "\033[33m", FAIL: "\033[31m", SKIP: "\033[90m"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ldap-user", help="also test an AD login + group mapping (prompts for password)")
    ap.add_argument("--check-egress", action="store_true", help="confirm there is no internet egress")
    ap.add_argument("--json", help="write a JSON report here (attach it when asking for help)")
    args = ap.parse_args()
    results = asyncio.run(run(args))
    tty = sys.stdout.isatty()
    print(f"\nMamba Brain self-check  (demo_mode={get_settings().demo_mode})\n")
    for r in results:
        st = f"{COLORS[r.status]}{r.status}\033[0m" if tty else r.status
        print(f"  {st:<{13 if tty else 4}} {r.name:<14} {r.detail}  ({r.ms} ms)")
    fails = [r for r in results if r.status == FAIL]
    print(f"\n{len(results) - len(fails)}/{len(results)} OK, {len(fails)} failed\n")
    if args.json:
        with open(args.json, "w") as f:
            json.dump([asdict(r) for r in results], f, indent=2, default=str)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
