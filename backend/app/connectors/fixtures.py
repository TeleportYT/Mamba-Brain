"""Demo-mode fixture data served through an httpx.MockTransport.

The mock still sits *under* ReadOnlyTransport, so demo mode exercises the exact
same read-only guard and parsing code as production.
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta

import httpx


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000+00:00")


# ------------------------------------------------------------------ APIC --- #
def _mo(cls: str, **attrs) -> dict:
    return {cls: {"attributes": attrs}}


def apic_handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    now = _now()
    if p.endswith("/class/faultInst.json"):
        flap = random.random() < 0.5  # a transient fault that comes and goes
        faults = [
            _mo("faultInst", code="F0532", severity="critical", lc="raised",
                dn="topology/pod-1/node-101/sys/phys-[eth1/49]/phys/fault-F0532",
                descr="Port is down, reason:linkDown(connected), used by:Fabric",
                created=_iso(now - timedelta(minutes=42)), cause="interface-physical-down"),
            _mo("faultInst", code="F1394", severity="major", lc="raised",
                dn="uni/tn-PROD/BD-BD_APP/fault-F1394",
                descr="BD BD_APP has no subnet but unicast routing is enabled",
                created=_iso(now - timedelta(hours=6)), cause="config-error"),
        ]
        if flap:
            faults.append(_mo("faultInst", code="F0546", severity="major", lc="raised",
                              dn="topology/pod-1/node-102/sys/phys-[eth1/12]/phys/fault-F0546",
                              descr="Port is down, reason:errDisabled", created=_iso(now),
                              cause="port-down"))
        return _apic_ok(faults)
    if p.endswith("/class/fabricNode.json"):
        return _apic_ok([_mo("fabricNode", **n) for n in _FABRIC_NODES])
    if p.endswith("/class/fabricPod.json"):
        return _apic_ok([_mo("fabricPod", id="1", dn="topology/pod-1", podType="physical"),
                         _mo("fabricPod", id="2", dn="topology/pod-2", podType="physical")])
    if p.endswith("/class/fabricHealthTotal.json"):
        return _apic_ok([_mo("fabricHealthTotal", dn="topology/health", cur="94"),
                         _mo("fabricHealthTotal", dn="topology/pod-1/health", cur="92")])
    if p.endswith("/class/fvTenant.json"):
        return _apic_ok([_mo("fvTenant", name=n, dn=f"uni/tn-{n}") for n in ("PROD", "DMZ", "common")])
    if p.endswith("/class/fvAEPg.json"):
        return _apic_ok([
            _mo("fvAEPg", name="EPG_WEB", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_WEB", pcEnfPref="unenforced"),
            _mo("fvAEPg", name="EPG_APP", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP", pcEnfPref="unenforced"),
            _mo("fvAEPg", name="EPG_DB", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_DB", pcEnfPref="enforced"),
            _mo("fvAEPg", name="EPG_LEGACY", dn="uni/tn-PROD/ap-AP_OLD/epg-EPG_LEGACY", pcEnfPref="unenforced"),
        ])
    if p.endswith("/class/fvBD.json"):
        return _apic_ok([
            _mo("fvBD", name="BD_WEB", dn="uni/tn-PROD/BD-BD_WEB", unicastRoute="yes", arpFlood="no",
                unkMacUcastAct="proxy", limitIpLearnToSubnets="yes"),
            _mo("fvBD", name="BD_APP", dn="uni/tn-PROD/BD-BD_APP", unicastRoute="yes", arpFlood="yes",
                unkMacUcastAct="flood", limitIpLearnToSubnets="no"),
        ])
    if p.endswith("/class/vzBrCP.json"):
        return _apic_ok([
            {"vzBrCP": {"attributes": {"name": "C_WEB_TO_APP", "dn": "uni/tn-PROD/brc-C_WEB_TO_APP", "scope": "context"},
                        "children": [{"vzSubj": {"attributes": {"name": "http"}, "children": [
                            {"vzRsSubjFiltAtt": {"attributes": {"tnVzFilterName": "F_HTTP"}}}]}}]}},
            {"vzBrCP": {"attributes": {"name": "C_APP_TO_DB", "dn": "uni/tn-PROD/brc-C_APP_TO_DB", "scope": "context"},
                        "children": [{"vzSubj": {"attributes": {"name": "sql"}, "children": [
                            {"vzRsSubjFiltAtt": {"attributes": {"tnVzFilterName": "F_SQL"}}}]}}]}},
            {"vzBrCP": {"attributes": {"name": "C_ANY_ANY_OLD", "dn": "uni/tn-PROD/brc-C_ANY_ANY_OLD", "scope": "context"},
                        "children": [{"vzSubj": {"attributes": {"name": "any"}, "children": [
                            {"vzRsSubjFiltAtt": {"attributes": {"tnVzFilterName": "default"}}}]}}]}},
            {"vzBrCP": {"attributes": {"name": "C_WEB_HTTP_DUP", "dn": "uni/tn-PROD/brc-C_WEB_HTTP_DUP", "scope": "context"},
                        "children": [{"vzSubj": {"attributes": {"name": "http"}, "children": [
                            {"vzRsSubjFiltAtt": {"attributes": {"tnVzFilterName": "F_HTTP"}}}]}}]}},
        ])
    if p.endswith("/class/fvRsProv.json"):
        return _apic_ok([
            _mo("fvRsProv", tnVzBrCPName="C_WEB_TO_APP", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP/rsprov-C_WEB_TO_APP"),
            _mo("fvRsProv", tnVzBrCPName="C_APP_TO_DB", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_DB/rsprov-C_APP_TO_DB"),
            _mo("fvRsProv", tnVzBrCPName="C_WEB_HTTP_DUP", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP/rsprov-C_WEB_HTTP_DUP"),
        ])
    if p.endswith("/class/fvRsCons.json"):
        return _apic_ok([
            _mo("fvRsCons", tnVzBrCPName="C_WEB_TO_APP", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_WEB/rscons-C_WEB_TO_APP"),
            _mo("fvRsCons", tnVzBrCPName="C_APP_TO_DB", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP/rscons-C_APP_TO_DB"),
            _mo("fvRsCons", tnVzBrCPName="C_WEB_HTTP_DUP", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_WEB/rscons-C_WEB_HTTP_DUP"),
        ])
    if p.startswith("/api/node/mo/uni/userext/user-") and p.endswith(".json"):
        user = p.split("/user-", 1)[1][:-5]
        return _apic_ok([{"aaaUser": {"attributes": {"name": user, "dn": f"uni/userext/user-{user}", "accountStatus": "active"},
                          "children": [{"aaaUserDomain": {"attributes": {"name": "all"}, "children": [
                              {"aaaUserRole": {"attributes": {"name": "read-all", "privType": "readPriv"}}}]}},
                                       {"aaaUserCert": {"attributes": {"name": "mamba"}}}]}}])
    if p.endswith("/class/fvCEp.json"):
        return _apic_ok([_mo("fvCEp", mac="00:50:56:AA:BB:01", ip="10.10.20.15",
                             dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP/cep-00:50:56:AA:BB:01", encap="vlan-120")])
    return httpx.Response(404, json={"imdata": [], "totalCount": "0"})


def _node(pod: int, nid: int, name: str, role: str, model: str, version: str, st: str = "active") -> dict:
    return {"id": str(nid), "name": name, "role": role, "model": model, "version": version, "fabricSt": st,
            "dn": f"topology/pod-{pod}/node-{nid}", "serial": f"FDO2{nid:05d}", "address": f"10.0.{pod}.{nid % 250}"}


# Multi-pod fabric: pod-1 = main DC, pod-2 = DR. Deliberate issues for the audit and pushback:
# leaf-102 is inactive, leaf-302 runs an older NX-OS than the rest.
_FABRIC_NODES = [
    _node(1, 1, "apic1", "controller", "APIC-SERVER-M4", "6.0(7e)"),
    _node(1, 2, "apic2", "controller", "APIC-SERVER-M4", "6.0(7e)"),
    _node(2, 3, "apic3", "controller", "APIC-SERVER-M4", "6.0(7e)"),
    _node(1, 1001, "spine-201", "spine", "N9K-C9364C-GX", "n9000-16.0(7e)"),
    _node(1, 1002, "spine-202", "spine", "N9K-C9364C-GX", "n9000-16.0(7e)"),
    _node(1, 101, "leaf-101", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(7e)"),
    _node(1, 102, "leaf-102", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(7e)", "inactive"),
    _node(1, 103, "leaf-103", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(7e)"),
    _node(1, 111, "border-leaf-201", "leaf", "N9K-C93600CD-GX", "n9000-16.0(7e)"),
    _node(1, 112, "border-leaf-202", "leaf", "N9K-C93600CD-GX", "n9000-16.0(7e)"),
    _node(2, 2001, "spine-301", "spine", "N9K-C9364C-GX", "n9000-16.0(7e)"),
    _node(2, 301, "leaf-301", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(7e)"),
    _node(2, 302, "leaf-302", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(3e)"),
]


# Second ACI site (its own APIC cluster). Deliberately one release behind DC1, so the
# cross-site version check has something to say, and with its own hardware fault.
_DC2_NODES = [
    _node(1, 1, "dc2-apic1", "controller", "APIC-SERVER-M4", "6.0(3e)"),
    _node(1, 2, "dc2-apic2", "controller", "APIC-SERVER-M4", "6.0(3e)"),
    _node(1, 3, "dc2-apic3", "controller", "APIC-SERVER-M4", "6.0(3e)"),
    _node(1, 1201, "dc2-spine-1", "spine", "N9K-C9364C-GX", "n9000-16.0(3e)"),
    _node(1, 1202, "dc2-spine-2", "spine", "N9K-C9364C-GX", "n9000-16.0(3e)"),
    _node(1, 1101, "dc2-leaf-1", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(3e)"),
    _node(1, 1102, "dc2-leaf-2", "leaf", "N9K-C93180YC-FX3", "n9000-16.0(3e)"),
    _node(1, 1111, "dc2-border-leaf-1", "leaf", "N9K-C93600CD-GX", "n9000-16.0(3e)"),
    _node(1, 1112, "dc2-border-leaf-2", "leaf", "N9K-C93600CD-GX", "n9000-16.0(3e)"),
]

APIC_DEMO_SITES = (("DC1", "https://apic-dc1.demo"), ("DC2", "https://apic-dc2.demo"))


def apic_dc2_handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    if p.endswith("/class/faultInst.json"):
        return _apic_ok([_mo("faultInst", code="F1451", severity="major", lc="raised",
                             dn="topology/pod-1/node-1202/sys/ch/psuslot-2/psu/fault-F1451",
                             descr="Power supply shutdown. (serial number DTM2133012X)",
                             created=_iso(_now() - timedelta(hours=3)), cause="equipment-offline")])
    if p.endswith("/class/fabricNode.json"):
        return _apic_ok([_mo("fabricNode", **n) for n in _DC2_NODES])
    if p.endswith("/class/fabricPod.json"):
        return _apic_ok([_mo("fabricPod", id="1", dn="topology/pod-1", podType="physical")])
    if p.endswith("/class/fabricHealthTotal.json"):
        return _apic_ok([_mo("fabricHealthTotal", dn="topology/health", cur="97")])
    if p.endswith("/class/fvCEp.json"):
        return _apic_ok([])  # the demo endpoint lives in DC1
    return apic_handler(request)  # tenants, EPGs, BDs and contracts are stretched: same objects on both sites


def apic_handler_for(site: str):
    return apic_dc2_handler if site.upper() == "DC2" else apic_handler


def _apic_ok(items: list) -> httpx.Response:
    return httpx.Response(200, json={"totalCount": str(len(items)), "imdata": items})


# ------------------------------------------------------------------- Avi --- #
def avi_handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    now = _now()
    if p == "/api/virtualservice-inventory":
        return httpx.Response(200, json={"count": 3, "results": [
            {"uuid": "virtualservice-1", "config": {"name": "vs-shop-web", "enabled": True,
             "vip": [{"ip_address": {"addr": "10.50.0.10"}}], "pool_ref": "/api/pool/pool-1"},
             "runtime": {"oper_status": {"state": "OPER_UP"}}, "health_score": {"health_score": 92}},
            {"uuid": "virtualservice-2", "config": {"name": "vs-payments", "enabled": True,
             "vip": [{"ip_address": {"addr": "10.50.0.20"}}], "pool_ref": "/api/pool/pool-2"},
             "runtime": {"oper_status": {"state": "OPER_DOWN", "reason": ["Pool pool-payments is down"]}},
             "health_score": {"health_score": 0}},
            {"uuid": "virtualservice-3", "config": {"name": "vs-intranet", "enabled": True,
             "vip": [{"ip_address": {"addr": "10.50.0.30"}}], "pool_ref": "/api/pool/pool-3"},
             "runtime": {"oper_status": {"state": "OPER_UP"}}, "health_score": {"health_score": 58}},
        ]})
    if p == "/api/pool-inventory":
        return httpx.Response(200, json={"count": 3, "results": [
            {"uuid": "pool-1", "config": {"name": "pool-shop-web", "servers": [
                {"ip": {"addr": "10.10.10.11"}, "enabled": True}, {"ip": {"addr": "10.10.10.12"}, "enabled": True}]},
             "runtime": {"oper_status": {"state": "OPER_UP"}, "num_servers_up": 2, "num_servers": 2}},
            {"uuid": "pool-2", "config": {"name": "pool-payments", "servers": [
                {"ip": {"addr": "10.10.30.5"}, "enabled": True}]},
             "runtime": {"oper_status": {"state": "OPER_DOWN"}, "num_servers_up": 0, "num_servers": 1}},
            {"uuid": "pool-3", "config": {"name": "pool-intranet", "servers": [
                {"ip": {"addr": "10.10.40.7"}, "enabled": True}, {"ip": {"addr": "10.10.40.8"}, "enabled": False}]},
             "runtime": {"oper_status": {"state": "OPER_UP"}, "num_servers_up": 1, "num_servers": 2}},
        ]})
    if p == "/api/sslkeyandcertificate":
        fmt = "%Y-%m-%d %H:%M:%S"
        return httpx.Response(200, json={"count": 3, "results": [
            {"uuid": "cert-1", "name": "shop.corp.local", "certificate": {
                "subject": {"common_name": "shop.corp.local"}, "not_after": (now + timedelta(days=200)).strftime(fmt)}},
            {"uuid": "cert-2", "name": "payments.corp.local", "certificate": {
                "subject": {"common_name": "payments.corp.local"}, "not_after": (now + timedelta(days=12)).strftime(fmt)}},
            {"uuid": "cert-3", "name": "intranet-wildcard", "certificate": {
                "subject": {"common_name": "*.intra.corp.local"}, "not_after": (now + timedelta(days=27)).strftime(fmt)}},
        ]})
    if p == "/api/user":
        base = f"{request.url.scheme}://{request.url.netloc.decode()}"
        name = request.url.params.get("username", "mamba-ro")
        return httpx.Response(200, json={"count": 1, "results": [
            {"uuid": "user-1", "username": name, "name": name,
             "access": [{"role_ref": f"{base}/api/role/role-readonly", "all_tenants": True}]}]})
    if p == "/api/role/role-readonly":
        return httpx.Response(200, json={"uuid": "role-readonly", "name": "Read-Only", "privileges": [
            {"resource": r, "type": "READ_ACCESS"} for r in
            ("PERMISSION_VIRTUALSERVICE", "PERMISSION_POOL", "PERMISSION_SSLKEYANDCERTIFICATE", "PERMISSION_SYSTEMCONFIGURATION")]})
    if p == "/api/initial-data":
        return httpx.Response(200, json={"version": {"Version": "22.1.6", "build": 9191}})
    if p.startswith("/api/analytics/metrics/virtualservice/"):
        return httpx.Response(200, json={"series": [{"header": {"name": "l4_client.avg_bandwidth"},
                                                     "data": [{"timestamp": _iso(now), "value": 1.2e7}]}]})
    return httpx.Response(404, json={"error": "not found"})


# --------------------------------------------------------------- Grafana --- #
def grafana_handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    now = _now()
    if p == "/api/alertmanager/grafana/api/v2/alerts":
        return httpx.Response(200, json=[
            {"fingerprint": "g-1a2b", "status": {"state": "active"},
             "labels": {"alertname": "BGP session down", "severity": "critical", "device": "border-leaf-201",
                        "peer": "172.16.0.1"},
             "annotations": {"summary": "BGP peer 172.16.0.1 down on border-leaf-201 for 6m"},
             "startsAt": _iso(now - timedelta(minutes=6))},
            {"fingerprint": "g-3c4d", "status": {"state": "active"},
             "labels": {"alertname": "Interface errors", "severity": "warning", "device": "leaf-103"},
             "annotations": {"summary": "CRC errors rising on eth1/7"}, "startsAt": _iso(now - timedelta(minutes=2))},
        ])
    if p == "/api/access-control/user/permissions":
        return httpx.Response(200, json={"alert.rules:read": ["folders:*"], "alert.instances:read": [""],
                                         "dashboards:read": ["dashboards:*"], "folders:read": ["folders:*"]})
    if p == "/api/health":
        return httpx.Response(200, json={"database": "ok", "version": "11.4.0"})
    if p == "/api/v1/provisioning/alert-rules":
        return httpx.Response(200, json=[{"uid": "r1", "title": "BGP session down"},
                                         {"uid": "r2", "title": "Interface errors"}])
    return httpx.Response(404, json={"message": "not found"})


def mock(handler) -> httpx.AsyncBaseTransport:
    return httpx.MockTransport(handler)


__all__ = ["APIC_DEMO_SITES", "apic_handler", "apic_handler_for", "apic_dc2_handler", "avi_handler", "grafana_handler", "mock", "json"]
