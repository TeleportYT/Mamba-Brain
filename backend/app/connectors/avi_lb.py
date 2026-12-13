"""VMware Avi (NSX ALB) REST client: READ-ONLY.

Uses HTTP Basic on every GET (enable "Allow Basic Authentication" under
System > Access Settings), so no POST /login is needed. The Avi user should
have the built-in "Read-Only" role on all tenants.

OpenBao secret `secret/mamba/avi` keys: username, password
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.config import get_secrets, get_settings
from app.connectors import fixtures
from app.connectors.readonly import ReadOnlyClient


@dataclass
class VirtualService:
    uuid: str
    name: str
    vip: str
    oper_state: str
    health: int | None
    reasons: list[str] = field(default_factory=list)
    pool_ref: str = ""


@dataclass
class Pool:
    uuid: str
    name: str
    members: list[str]
    members_enabled: int
    servers_up: int
    oper_state: str


@dataclass
class Certificate:
    uuid: str
    name: str
    common_name: str
    not_after: datetime | None

    @property
    def days_left(self) -> int | None:
        if not self.not_after:
            return None
        return (self.not_after - datetime.now(UTC)).days


class AviClient:
    def __init__(self, client: ReadOnlyClient):
        self._c = client

    @classmethod
    def from_settings(cls) -> AviClient:
        s = get_settings()
        headers = {"X-Avi-Version": s.avi_api_version, "X-Avi-Tenant": s.avi_tenant}
        if s.demo_mode:
            return cls(ReadOnlyClient("avi", "https://avi.demo", headers=headers,
                                      transport=fixtures.mock(fixtures.avi_handler)))
        sec = get_secrets().read("avi")
        return cls(ReadOnlyClient("avi", s.avi_url, headers=headers,
                                  auth=(sec["username"], sec["password"]), verify=s.tls_verify(s.avi_verify_tls)))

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
        out = []
        async for p in self._c.get_paged("/api/pool-inventory", {"include_name": "true", "page_size": 200}):
            cfg, rt = p.get("config", {}), p.get("runtime", {})
            servers = cfg.get("servers", [])
            out.append(Pool(
                uuid=p.get("uuid", ""), name=cfg.get("name", ""),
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
