"""VMware Avi (NSX ALB) REST client: READ-ONLY.

Uses HTTP Basic on every GET (enable "Allow Basic Authentication" under
System > Access Settings), so no POST /login is needed. The Avi user should
have the built-in "Read-Only" role on all tenants.

Several controllers (Avi "sites") are managed on the Sites page; AviFleet reads them all behind the same
interface and tags results with `site` when there is more than one.

Login per site: OpenBao secret/mamba/sites/<id> (set on the Sites page), else `secret/mamba/avi`
keys: username, password
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.config import get_settings
from app.connectors import fixtures
from app.connectors.readonly import ReadOnlyClient

log = logging.getLogger("mamba.connectors.avi")


@dataclass
class VirtualService:
    uuid: str
    name: str
    vip: str
    oper_state: str
    health: int | None
    reasons: list[str] = field(default_factory=list)
    pool_ref: str = ""
    site: str = ""


@dataclass
class Pool:
    uuid: str
    name: str
    members: list[str]
    members_enabled: int
    servers_up: int
    oper_state: str
    site: str = ""


@dataclass
class Certificate:
    uuid: str
    name: str
    common_name: str
    not_after: datetime | None
    site: str = ""

    @property
    def days_left(self) -> int | None:
        if not self.not_after:
            return None
        return (self.not_after - datetime.now(UTC)).days


class AviClient:
    def __init__(self, client: ReadOnlyClient, site: str = ""):
        self._c = client
        self.site = site

    @classmethod
    def from_settings(cls) -> AviFleet:
        """Every enabled Avi site (Sites page), behind one interface."""
        return AviFleet.from_settings()

    @classmethod
    def for_site(cls, cfg) -> AviClient:
        """One controller. `cfg` is an app.sites.SiteCfg (tenant / api_version may be set per site)."""
        from app import sites

        s = get_settings()
        opts = cfg.options or {}
        headers = {"X-Avi-Version": str(opts.get("api_version") or s.avi_api_version),
                   "X-Avi-Tenant": str(opts.get("tenant") or s.avi_tenant)}
        if s.demo_mode:
            return cls(ReadOnlyClient("avi", cfg.url or "https://avi.demo", headers=headers,
                                      transport=fixtures.mock(fixtures.avi_handler)), cfg.name)
        sec = sites.credentials(cfg)
        return cls(ReadOnlyClient("avi", cfg.url, headers=headers, auth=(sec["username"], sec["password"]),
                                  verify=sites.verify(cfg)), cfg.name)

    async def version(self) -> str:
        """Controller software version, e.g. '22.1.6' (GET /api/initial-data)."""
        data = await self._c.get_json("/api/initial-data")
        return str(((data or {}).get("version") or {}).get("Version", ""))

    async def virtual_services(self) -> list[VirtualService]:
        out = []
        async for vs in self._c.get_paged("/api/virtualservice-inventory",
                                          {"include_name": "true", "page_size": 200}):
            cfg, rt = vs.get("config", {}), vs.get("runtime", {})
            vips = [v.get("ip_address", {}).get("addr", "") for v in cfg.get("vip", [])]
            st = rt.get("oper_status", {})
            out.append(VirtualService(
                uuid=vs.get("uuid", ""), name=cfg.get("name", ""), vip=",".join(filter(None, vips)),
                oper_state=st.get("state", "UNKNOWN"), reasons=list(st.get("reason", [])),
                health=(vs.get("health_score") or {}).get("health_score"), pool_ref=cfg.get("pool_ref", ""),
            ))
        return out

    async def pools(self) -> list[Pool]:
        """Pool members come from /api/pool (config); state from /api/pool-inventory (runtime), joined by uuid.

        On Avi 22.1.x the inventory has no `config.servers`, so reading members from it made every pool look
        empty (handoff F6). The inventory's own server list is still used if a pool is missing from /api/pool.
        """
        servers_by_uuid: dict[str, list] = {}
        async for p in self._c.get_paged("/api/pool", {"fields": "uuid,name,servers", "page_size": 200}):
            servers_by_uuid[p.get("uuid", "")] = p.get("servers") or []
        out = []
        async for p in self._c.get_paged("/api/pool-inventory", {"include_name": "true", "page_size": 200}):
            cfg, rt = p.get("config", {}), p.get("runtime", {})
            uuid = p.get("uuid", "")
            servers = servers_by_uuid.get(uuid) or cfg.get("servers") or []
            out.append(Pool(
                uuid=uuid, name=cfg.get("name", ""),
                members=[s.get("ip", {}).get("addr", "") for s in servers],
                members_enabled=sum(1 for s in servers if s.get("enabled", True)),
                servers_up=int(rt.get("num_servers_up", 0)),
                oper_state=rt.get("oper_status", {}).get("state", "UNKNOWN"),
            ))
        return out

    async def certificates(self) -> list[Certificate]:
        out = []
        async for c in self._c.get_paged("/api/sslkeyandcertificate",
                                         {"fields": "name,certificate", "page_size": 200}):
            cert = c.get("certificate", {})
            na = cert.get("not_after")
            dt = None
            if na:
                try:
                    dt = datetime.strptime(na, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
                except ValueError:
                    dt = None
            out.append(Certificate(uuid=c.get("uuid", ""), name=c.get("name", ""),
                                   common_name=cert.get("subject", {}).get("common_name", ""), not_after=dt))
        return out

    async def vs_metric(self, vs_uuid: str, metric_id: str = "l4_client.avg_bandwidth",
                        step: int = 300, limit: int = 12) -> list[dict]:
        data = await self._c.get_json(f"/api/analytics/metrics/virtualservice/{vs_uuid}",
                                      {"metric_id": metric_id, "step": step, "limit": limit})
        series = data.get("series", [])
        return series[0].get("data", []) if series else []

    async def aclose(self) -> None:
        await self._c.aclose()


class AviFleet:
    """All enabled Avi controllers behind the AviClient interface.

    Results carry `site` only when more than one controller is configured (single-site output is unchanged).
    A controller that fails is skipped and recorded in `errors`; if every controller fails, the error is raised
    so callers see the same failure they saw with one controller.
    """

    def __init__(self, clients: list[AviClient], multi: bool | None = None):
        self.clients = clients
        self.multi = len(clients) > 1 if multi is None else multi
        self.errors: dict[str, str] = {}

    @classmethod
    def from_settings(cls, only: str | None = None) -> AviFleet:
        from app import sites

        cfgs = sites.current("avi")
        multi = len(cfgs) > 1
        if only:
            cfgs = [x for x in cfgs if x.name.lower() == only.lower()]
        fleet = cls([], multi)
        for cfg in cfgs:
            try:
                fleet.clients.append(AviClient.for_site(cfg))
            except Exception as exc:  # one site without a login must not hide the others
                log.warning("Avi site %s not usable: %s", cfg.name, exc)
                fleet.errors[cfg.name] = f"{type(exc).__name__}: {exc}"[:200]
        return fleet

    @property
    def sites(self) -> list[str]:
        return [c.site for c in self.clients] + [n for n in self.errors if n not in {c.site for c in self.clients}]

    async def _each(self, method: str, *args) -> list:
        async def one(c: AviClient):
            try:
                return c.site, await getattr(c, method)(*args), None
            except Exception as exc:
                log.warning("Avi site %s read failed: %s", c.site, exc)
                self.errors[c.site or "main"] = f"{type(exc).__name__}: {exc}"[:200]
                return c.site, None, exc
        res = await asyncio.gather(*(one(c) for c in self.clients))
        ok = [(site, v) for site, v, exc in res if exc is None]
        if not ok:
            if res:
                raise res[0][2]
            if self.errors:
                raise RuntimeError("no usable Avi site: " + "; ".join(f"{k}: {v}" for k, v in self.errors.items()))
        return ok

    async def _tagged(self, method: str) -> list:
        out = []
        for site, items in await self._each(method):
            for x in items:
                x.site = site if self.multi else ""
                out.append(x)
        return out

    async def versions(self) -> dict[str, str]:
        return {site: v for site, v in await self._each("version")}

    async def version(self) -> str:
        vs = await self.versions()
        return next(iter(vs.values()), "")

    async def virtual_services(self) -> list[VirtualService]:
        return await self._tagged("virtual_services")

    async def pools(self) -> list[Pool]:
        return await self._tagged("pools")

    async def certificates(self) -> list[Certificate]:
        return await self._tagged("certificates")

    async def vs_metric(self, vs_uuid: str, metric_id: str = "l4_client.avg_bandwidth",
                        step: int = 300, limit: int = 12) -> list[dict]:
        for _, data in await self._each("vs_metric", vs_uuid, metric_id, step, limit):
            if data:
                return data
        return []

    async def aclose(self) -> None:
        for c in self.clients:
            await c.aclose()
