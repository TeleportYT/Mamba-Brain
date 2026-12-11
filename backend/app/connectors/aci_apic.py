"""Cisco APIC REST client: READ-ONLY.

Auth uses APIC X.509 certificate request signing, so no POST to aaaLogin is
ever needed: every request is an independently signed GET. The APIC local
user behind the certificate should hold only the `read-all` role (or a custom
read-only role) on the `all` security domain.

OpenBao secret `secret/mamba/apic` keys: username, cert_name, private_key_pem
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app.config import get_secrets, get_settings
from app.connectors import fixtures
from app.connectors.readonly import ReadOnlyClient


class ApicSignatureAuth(httpx.Auth):
    """Signs each request: RSA-SHA256 over METHOD + path?query + body."""

    def __init__(self, username: str, cert_name: str, private_key_pem: str):
        self.cert_dn = f"uni/userext/user-{username}/usercert-{cert_name}"
        self._key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)

    def auth_flow(self, request: httpx.Request):
        payload = request.method.encode() + request.url.raw_path + (request.content or b"")
        sig = self._key.sign(payload, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr]
        request.headers["Cookie"] = (
            f"APIC-Request-Signature={base64.b64encode(sig).decode()}; "
            f"APIC-Certificate-Algorithm=v1.0; "
            f"APIC-Certificate-Fingerprint=fingerprint; "
            f"APIC-Certificate-DN={self.cert_dn}"
        )
        yield request


@dataclass
class AciFault:
    code: str
    severity: str
    dn: str
    descr: str
    created: str
    cause: str = ""


@dataclass
class Contract:
    name: str
    dn: str
    tenant: str
    filters: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    consumers: list[str] = field(default_factory=list)


def _attrs(items: list[dict], cls: str) -> list[dict]:
    return [i[cls]["attributes"] for i in items if cls in i]


def _tenant_of(dn: str) -> str:
    for part in dn.split("/"):
        if part.startswith("tn-"):
            return part[3:]
    return ""


def _epg_of(dn: str) -> str:
    # uni/tn-X/ap-Y/epg-Z/rsprov-C -> uni/tn-X/ap-Y/epg-Z
    return dn.split("/rsprov-")[0].split("/rscons-")[0]


class ApicClient:
    def __init__(self, client: ReadOnlyClient):
        self._c = client

    @classmethod
    def from_settings(cls) -> ApicClient:
        s = get_settings()
        if s.demo_mode:
            return cls(ReadOnlyClient("apic", "https://apic.demo", transport=fixtures.mock(fixtures.apic_handler)))
        sec = get_secrets().read("apic")
        auth = ApicSignatureAuth(sec["username"], sec["cert_name"], sec["private_key_pem"])
        return cls(ReadOnlyClient("apic", s.apic_url, auth=auth, verify=s.tls_verify(s.apic_verify_tls)))

    async def _class(self, cls: str, **params: Any) -> list[dict]:
        data = await self._c.get_json(f"/api/node/class/{cls}.json", params or None)
        return data.get("imdata", [])

    async def faults(self, severities: tuple[str, ...] = ("critical", "major")) -> list[AciFault]:
        flt = "or(" + ",".join(f'eq(faultInst.severity,"{s}")' for s in severities) + ")"
        items = await self._class("faultInst", **{"query-target-filter": flt})
        return [
            AciFault(code=a.get("code", ""), severity=a.get("severity", ""), dn=a.get("dn", ""),
                     descr=a.get("descr", ""), created=a.get("created", ""), cause=a.get("cause", ""))
            for a in _attrs(items, "faultInst")
            if a.get("lc", "raised") in ("raised", "soaking", "raised-clearing")
        ]

    async def fabric_health(self) -> dict[str, int]:
        items = await self._class("fabricHealthTotal")
        return {a["dn"]: int(a.get("cur", 0)) for a in _attrs(items, "fabricHealthTotal")}

    async def fabric_nodes(self) -> list[dict]:
        """Controllers, spines and leaves with pod, model, software version and fabric state."""
        out = []
        for a in _attrs(await self._class("fabricNode"), "fabricNode"):
            pod = a.get("dn", "").split("/")[1].removeprefix("pod-") if a.get("dn", "").count("/") >= 2 else ""
            out.append({**{k: a.get(k, "") for k in ("id", "name", "role", "model", "version", "fabricSt",
                                                       "serial", "address", "dn")}, "pod": pod})
        return sorted(out, key=lambda n: (n["pod"], n["role"], n["name"]))

    async def tenants(self) -> list[str]:
        return [a["name"] for a in _attrs(await self._class("fvTenant"), "fvTenant")]

    async def epgs(self) -> list[dict]:
        return _attrs(await self._class("fvAEPg"), "fvAEPg")

    async def bridge_domains(self) -> list[dict]:
        return _attrs(await self._class("fvBD"), "fvBD")

    async def contracts(self) -> list[Contract]:
        raw = await self._class("vzBrCP", **{"rsp-subtree": "full", "rsp-subtree-class": "vzSubj,vzRsSubjFiltAtt"})
        out: dict[str, Contract] = {}
        for item in raw:
            mo = item.get("vzBrCP", {})
            a = mo.get("attributes", {})
            filters: list[str] = []
            for subj in mo.get("children", []):
                for ch in subj.get("vzSubj", {}).get("children", []):
                    f = ch.get("vzRsSubjFiltAtt", {}).get("attributes", {}).get("tnVzFilterName")
                    if f:
                        filters.append(f)
            out[a["name"]] = Contract(name=a["name"], dn=a["dn"], tenant=_tenant_of(a["dn"]),
                                      filters=sorted(set(filters)))
        for rel, attr in (("fvRsProv", "providers"), ("fvRsCons", "consumers")):
            for r in _attrs(await self._class(rel), rel):
                c = out.get(r.get("tnVzBrCPName", ""))
                if c:
                    getattr(c, attr).append(_epg_of(r["dn"]))
        return list(out.values())

    async def find_endpoint(self, ip_or_mac: str) -> list[dict]:
        key = "mac" if ":" in ip_or_mac and ip_or_mac.count(":") == 5 else "ip"
        items = await self._class("fvCEp", **{"query-target-filter": f'eq(fvCEp.{key},"{ip_or_mac}")'})
        return _attrs(items, "fvCEp")

    async def aclose(self) -> None:
        await self._c.aclose()
