"""Nexus Dashboard Orchestrator (NDO), read-only.

Which ACI objects are defined in NDO schemas/templates (and so pushed to, and stretched across, sites) and
which exist only on one site's APIC. NDO is used for part of the policy, so this answers "who owns this
object?" and "is the template actually on the fabric?".

Authentication is a Nexus Dashboard API key on every GET (`X-Nd-Username` + `X-Nd-Apikey`, a local ND user
with a read-only role), so there is no login POST and the client stays GET-only like every other connector.
Credentials: OpenBao `secret/mamba/ndo` {username, api_key}.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from app.config import get_secrets, get_settings
from app.connectors import fixtures
from app.connectors.readonly import ReadOnlyClient

log = logging.getLogger("mamba.ndo")

KINDS = {"epg": "EPG", "bd": "BD", "vrf": "VRF", "contract": "contract", "l3out_epg": "external EPG"}


@dataclass
class NdoObject:
    kind: str  # epg | bd | vrf | contract | l3out_epg
    name: str
    tenant: str
    schema: str
    template: str
    anp: str = ""
    sites: list[str] = field(default_factory=list)  # Mamba site names the template is associated with

    @property
    def stretched(self) -> bool:
        return len(self.sites) > 1


def configured() -> bool:
    return bool(get_settings().ndo_url) or get_settings().demo_mode


class NdoClient:
    def __init__(self, client: ReadOnlyClient):
        self._c = client

    @classmethod
    def from_settings(cls) -> NdoClient:
        s = get_settings()
        if s.demo_mode and not s.ndo_url:
            return cls(ReadOnlyClient("ndo", "https://ndo.demo", transport=fixtures.mock(fixtures.ndo_handler)))
        if not s.ndo_url:
            raise RuntimeError("NDO is not configured (MAMBA_NDO_URL)")
        sec = get_secrets().read("ndo")
        headers = {"X-Nd-Username": sec["username"], "X-Nd-Apikey": sec["api_key"]}
        return cls(ReadOnlyClient("ndo", s.ndo_url, headers=headers, verify=s.tls_verify(s.ndo_verify_tls)))

    async def sites(self) -> dict[str, str]:
        """NDO site id -> Mamba site name (MAMBA_NDO_SITE_MAP renames; otherwise NDO's own name)."""
        data = await self._c.get_json("/mso/api/v1/sites")
        rename = site_map()
        return {s["id"]: rename.get(s.get("name", "").lower(), s.get("name", s["id"]))
                for s in data.get("sites", []) if s.get("id")}

    async def tenants(self) -> dict[str, str]:
        data = await self._c.get_json("/mso/api/v1/tenants")
        return {t["id"]: t.get("name") or t.get("displayName", t["id"]) for t in data.get("tenants", [])}

    async def schemas(self) -> list[dict]:
        """Every schema in full: the identity list first, then each schema (at most 4 at a time)."""
        ids = await self._c.get_json("/mso/api/v1/schemas/list-identity")
        gate = asyncio.Semaphore(4)

        async def one(sid: str):
            async with gate:
                return await self._c.get_json(f"/mso/api/v1/schemas/{sid}")

        return list(await asyncio.gather(*(one(x["id"]) for x in ids.get("schemas", []) if x.get("id"))))

    async def objects(self) -> list[NdoObject]:
        sites, tenants, schemas = await asyncio.gather(self.sites(), self.tenants(), self.schemas())
        out: list[NdoObject] = []
        for sch in schemas:
            sname = sch.get("displayName") or sch.get("name") or sch.get("id", "")
            assoc: dict[str, list[str]] = {}
            for st in sch.get("sites", []):
                assoc.setdefault(st.get("templateName", ""), []).append(sites.get(st.get("siteId", ""),
                                                                                 st.get("siteId", "")))
            for tpl in sch.get("templates", []):
                tname = tpl.get("name", "")
                tenant = tenants.get(tpl.get("tenantId", ""), tpl.get("tenantId", ""))
                on = sorted(set(assoc.get(tname, [])))
                label = tpl.get("displayName") or tname
                found = [("epg", epg.get("name", ""), anp.get("name", ""))
                         for anp in tpl.get("anps", []) for epg in anp.get("epgs", [])]
                for key, kind in (("bds", "bd"), ("vrfs", "vrf"), ("contracts", "contract"),
                                  ("externalEpgs", "l3out_epg")):
                    found += [(kind, obj.get("name", ""), "") for obj in tpl.get(key, [])]
                out += [NdoObject(kind, name, tenant, sname, label, anp, on) for kind, name, anp in found]
        return out

    async def aclose(self) -> None:
        await self._c.aclose()


def site_map() -> dict[str, str]:
    """MAMBA_NDO_SITE_MAP=NDO_NAME=MAMBA_SITE,... when NDO names a site differently from MAMBA_APIC_SITES."""
    out = {}
    for part in get_settings().ndo_site_map.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


@dataclass
class Ownership:
    """NDO vs each site's APIC, for EPGs and BDs (the objects the APIC inventory reads)."""

    managed: list[dict[str, Any]] = field(default_factory=list)  # in NDO and on the site's APIC
    not_deployed: list[dict[str, Any]] = field(default_factory=list)  # in a template for the site, not on its APIC
    site_local: list[dict[str, Any]] = field(default_factory=list)  # on the APIC, in no NDO template for that site
    orphaned: list[dict[str, Any]] = field(default_factory=list)  # APIC says NDO made it; no template has it now


def _key(kind: str, tenant: str, name: str, anp: str = "") -> tuple:
    return (kind, tenant.lower(), anp.lower() if kind == "epg" else "", name.lower())


def compare(ndo: list[NdoObject], apic_by_site: dict[str, dict[str, list[dict]]]) -> Ownership:
    """`apic_by_site` = {site: {"epg": [fvAEPg attrs], "bd": [fvBD attrs]}} (site "" = single site)."""
    from app.connectors.aci_apic import _tenant_of

    res = Ownership()
    wanted: dict[str, set[tuple]] = {}
    for o in ndo:
        if o.kind not in ("epg", "bd"):
            continue
        for site in o.sites or [""]:
            wanted.setdefault(site.lower(), set()).add(_key(o.kind, o.tenant, o.name, o.anp))
    by_key = {(_key(o.kind, o.tenant, o.name, o.anp)): o for o in ndo}
    for site, objs in apic_by_site.items():
        want = wanted.get(site.lower(), set()) | (wanted.get("", set()) if not site else set())
        seen = set()
        for kind in ("epg", "bd"):
            for a in objs.get(kind, []):
                dn = a.get("dn", "")
                anp = dn.split("/ap-", 1)[1].split("/", 1)[0] if kind == "epg" and "/ap-" in dn else ""
                k = _key(kind, _tenant_of(dn), a.get("name", ""), anp)
                seen.add(k)
                row = {"site": site, "kind": kind, "name": a.get("name", ""), "tenant": _tenant_of(dn), "anp": anp}
                if k in want:
                    o = by_key[k]
                    res.managed.append({**row, "schema": o.schema, "template": o.template, "stretched": o.stretched})
                elif "orchestrator:msc" in str(a.get("annotation", "")):
                    res.orphaned.append(row)
                else:
                    res.site_local.append(row)
        for k in sorted(want - seen):
            o = by_key[k]
            res.not_deployed.append({"site": site, "kind": o.kind, "name": o.name, "tenant": o.tenant, "anp": o.anp,
                                     "schema": o.schema, "template": o.template})
    return res
