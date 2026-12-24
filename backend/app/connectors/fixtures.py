"""Demo-mode fixture data served through an httpx.MockTransport.

The mock still sits *under* ReadOnlyTransport, so demo mode exercises the exact
same read-only guard and parsing code as production.
"""

from __future__ import annotations

import json
import random
import re
from datetime import UTC, datetime, timedelta

import httpx


def _now() -> datetime:
    return datetime.now(UTC)


# Faults and alerts started at fixed times before the simulator started, so every read (and the
# alert panel, which records when it first saw them) tells the same story however long it runs.
_EPOCH = _now()


def reanchor() -> None:
    """Move the story's "now" to the real now (evals: a long run must not age the faults out of "last hour")."""
    global _EPOCH
    _EPOCH = _now()


def _ago(**delta: float) -> datetime:
    return _EPOCH - timedelta(**delta)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000+00:00")


# ------------------------------------------------------------------ APIC --- #
def _mo(cls: str, **attrs) -> dict:
    return {cls: {"attributes": attrs}}


def apic_paged(handler):
    """Serve APIC class queries the way a real APIC pages them: `page` (0-based) and
    `page-size` slice `imdata`, while `totalCount` stays the full count."""
    def paged(request: httpx.Request) -> httpx.Response:
        resp = handler(request)
        if resp.status_code == 200 and request.url.params.get("rsp-subtree-include") == "count":
            n = len(json.loads(resp.content).get("imdata", []))
            return httpx.Response(200, json={"totalCount": "1", "imdata": [
                {"moCount": {"attributes": {"count": str(n), "dn": ""}}}]})
        size = request.url.params.get("page-size")
        if resp.status_code != 200 or not size:
            return resp
        body = json.loads(resp.content)
        page, size_i = int(request.url.params.get("page", "0")), int(size)
        body["imdata"] = body.get("imdata", [])[page * size_i:(page + 1) * size_i]
        return httpx.Response(200, json=body)
    return paged


def _apic_base(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    now = _now()
    if p.endswith("/class/faultInst.json"):
        flap = random.random() < 0.5  # a transient fault that comes and goes
        faults = [
            _mo("faultInst", code="F0532", severity="critical", lc="raised",
                dn="topology/pod-1/node-101/sys/phys-[eth1/49]/phys/fault-F0532",
                descr="Port is down, reason:linkDown(connected), used by:Fabric",
                created=_iso(_ago(minutes=42)), cause="interface-physical-down"),
            _mo("faultInst", code="F1394", severity="major", lc="raised",
                dn="uni/tn-PROD/BD-BD_APP/fault-F1394",
                descr="BD BD_APP has no subnet but unicast routing is enabled",
                created=_iso(_ago(hours=6)), cause="config-error"),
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
            _mo("fvAEPg", name="EPG_WEB", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_WEB", annotation="orchestrator:msc", pcEnfPref="unenforced"),
            _mo("fvAEPg", name="EPG_APP", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP", annotation="orchestrator:msc", pcEnfPref="unenforced"),
            _mo("fvAEPg", name="EPG_DB", dn="uni/tn-PROD/ap-AP_SHOP/epg-EPG_DB", annotation="orchestrator:msc", pcEnfPref="enforced"),
            _mo("fvAEPg", name="EPG_LEGACY", dn="uni/tn-PROD/ap-AP_OLD/epg-EPG_LEGACY", pcEnfPref="unenforced"),
        ])
    if p.endswith("/class/fvBD.json"):
        return _apic_ok([
            _mo("fvBD", name="BD_WEB", dn="uni/tn-PROD/BD-BD_WEB", annotation="orchestrator:msc", unicastRoute="yes", arpFlood="no",
                unkMacUcastAct="proxy", limitIpLearnToSubnets="yes"),
            _mo("fvBD", name="BD_APP", dn="uni/tn-PROD/BD-BD_APP", annotation="orchestrator:msc", unicastRoute="yes", arpFlood="yes",
                unkMacUcastAct="flood", limitIpLearnToSubnets="no"),
        ])
    if p.endswith("/class/fvCtx.json"):
        return _apic_ok([_mo("fvCtx", name=v, dn=f"uni/tn-{t}/ctx-{v}", pcEnfPref="enforced")
                         for t, v in (("PROD", "VRF_PROD"), ("DMZ", "VRF_DMZ"), ("common", "VRF_SHARED"))])
    if p.endswith("/class/fvRsCtx.json"):
        return _apic_ok([_mo("fvRsCtx", dn=f"uni/tn-PROD/BD-{b}/rsctx", tnFvCtxName="VRF_PROD",
                             tDn="uni/tn-PROD/ctx-VRF_PROD") for b in ("BD_WEB", "BD_APP")])
    if p.endswith("/class/fvSubnet.json"):  # BD_APP has none: that is the story of fault F1394
        return _apic_ok([_mo("fvSubnet", dn="uni/tn-PROD/BD-BD_WEB/subnet-[10.10.10.1/24]", ip="10.10.10.1/24",
                             scope="public")])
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
    if p.endswith("/class/aaaModLR.json"):
        return _apic_ok(_changes(_DC1_CHANGES))
    if p.endswith("/class/fvCEp.json"):
        eps = _VMM_ENDPOINTS if request.url.params.get("rsp-subtree") else [
            _mo("fvCEp", **next(iter(e.values()))["attributes"]) for e in _VMM_ENDPOINTS]
        return _apic_ok(apic_filter(eps, request.url.params.get("query-target-filter")))
    vmm = _VMM.get(p.rsplit("/", 1)[-1].removesuffix(".json")) if "/class/" in p else None
    if vmm is not None:
        return _apic_ok(vmm)
    return httpx.Response(404, json={"imdata": [], "totalCount": "0"})


# ---- VMM integration (vCenter through APIC): synthetic. One VMware domain DVS-PROD on vCenter vc01 in DC1.
# esxi-03 has no LLDP/CDP neighbour on its uplinks, so ACI can't tell which leaf it sits behind: EPGs with
# on-demand immediacy never deploy there, and web02 (the F5 web_pool member that is down) runs on it.
_VC = "comp/prov-VMware/ctrlr-[DVS-PROD]-vc01"
_HOSTS = [("host-101", "esxi-01.corp.local", [("vmnic0", "leaf-101", "eth1/5"), ("vmnic1", "leaf-102", "eth1/5")]),
          ("host-102", "esxi-02.corp.local", [("vmnic0", "leaf-101", "eth1/6"), ("vmnic1", "leaf-102", "eth1/6")]),
          ("host-103", "esxi-03.corp.local", [])]
_VMS = [("vm-1001", "web01", "poweredOn", "host-101", "00:50:56:AA:BB:01", "10.10.20.15", "EPG_APP", "vlan-120",
         "topology/pod-1/protpaths-101-102/pathep-[esxi-01_vpc]"),
        ("vm-1002", "web02", "poweredOn", "host-103", "00:50:56:AA:BB:02", "10.10.20.16", "EPG_WEB", "vlan-121", ""),
        ("vm-1003", "app01", "poweredOn", "host-102", "00:50:56:AA:BB:11", "10.10.21.11", "EPG_APP", "vlan-122",
         "topology/pod-1/protpaths-101-102/pathep-[esxi-02_vpc]"),
        ("vm-1004", "db01", "poweredOff", "host-102", "00:50:56:AA:BB:21", "", "EPG_DB", "vlan-123", "")]
_VMM = {
    "vmmDomP": [_mo("vmmDomP", name="DVS-PROD", dn="uni/vmmp-VMware/dom-DVS-PROD", mode="default",
                    enfPref="hw", encapMode="vlan")],
    "compCtrlr": [_mo("compCtrlr", name="vc01", dn=_VC, hostOrIp="vc01.corp.local", operSt="online",
                      version="VMware vCenter Server 8.0.2", rootContName="DC1-Datacenter", domName="DVS-PROD")],
    "compHv": [_mo("compHv", name=n, dn=f"{_VC}/hv-{h}", state="connected", status="", countUplink=str(len(up)))
               for h, n, up in _HOSTS],
    "hvsAdj": [_mo("hvsAdj", dn=f"{_VC}/hv-{h}/if-[{nic}]/adj-1", ifId=nic, nbrName=leaf, nbrDesc=port, proto="LLDP",
                   nbrKey=f"{leaf}:{port}")
               for h, _, up in _HOSTS for nic, leaf, port in up],
    "compVm": [_mo("compVm", name=n, dn=f"{_VC}/vm-{v}", state=st, os="Rocky Linux 9", cfgdOs="")
               for v, n, st, *_ in _VMS],
    "vmmEpPD": [_mo("vmmEpPD", name=f"PROD|AP_SHOP|{e}", dn=f"uni/vmmp-VMware/dom-DVS-PROD/eppd-[uni/tn-PROD/ap-AP_SHOP/epg-{e}]",
                    encap=v, epgPKey=f"uni/tn-PROD/ap-AP_SHOP/epg-{e}")
                for e, v in (("EPG_WEB", "vlan-121"), ("EPG_APP", "vlan-122"), ("EPG_DB", "vlan-123"))],
    "fvRsDomAtt": [_mo("fvRsDomAtt", dn=f"{epg}/rsdomAtt-[uni/vmmp-VMware/dom-DVS-PROD]",
                       tDn="uni/vmmp-VMware/dom-DVS-PROD", resImedcy=res, instrImedcy=ins)
                   for epg, res, ins in (("uni/tn-PROD/ap-AP_SHOP/epg-EPG_WEB", "lazy", "lazy"),
                                         ("uni/tn-PROD/ap-AP_SHOP/epg-EPG_APP", "immediate", "immediate"),
                                         ("uni/tn-PROD/ap-AP_SHOP/epg-EPG_DB", "lazy", "lazy"),
                                         # attached to the domain, but no port group was ever pushed to vCenter
                                         ("uni/tn-PROD/ap-AP_OLD/epg-EPG_LEGACY", "lazy", "lazy"))],
}
# ---- Fabric edge: an L3Out to the Palo Alto firewall pair and a PBR service graph through it (synthetic).
# The BGP session on border-leaf-202 is down (idle), so the fabric's path to the firewall has no redundancy.
_L3O = "uni/tn-PROD/out-L3O_FW_EDGE"
_EDGE = {
    "l3extOut": [_mo("l3extOut", name="L3O_FW_EDGE", dn=_L3O, descr="to fw-edge-01 (Palo Alto)")],
    "l3extRsEctx": [_mo("l3extRsEctx", dn=f"{_L3O}/rsectx", tnFvCtxName="VRF_PROD")],
    "l3extRsPathL3OutAtt": [
        _mo("l3extRsPathL3OutAtt", dn=f"{_L3O}/lnodep-BL/lifp-FW/rspathL3OutAtt-[topology/pod-1/paths-{n}/pathep-[eth1/48]]",
            tDn=f"topology/pod-1/paths-{n}/pathep-[eth1/48]", addr=a, encap="vlan-100", ifInstT="sub-interface")
        for n, a in (("201", "10.255.10.1/30"), ("202", "10.255.10.5/30"))],
    "bgpPeerEntry": [
        _mo("bgpPeerEntry", dn=f"topology/pod-1/node-{n}/sys/bgp/inst/dom-PROD:VRF_PROD/peer-[{ip}]/ent-[{ip}]",
            addr=ip, operSt=st, type="ebgp", lastFlapTs=_iso(_ago(hours=h)))
        for n, ip, st, h in (("201", "10.255.10.2", "established", 300), ("202", "10.255.10.6", "idle", 5))],
    "vnsLDevVip": [_mo("vnsLDevVip", name="PA-FW-CLUSTER", dn="uni/tn-PROD/lDevVip-PA-FW-CLUSTER", svcType="FW",
                       funcType="GoTo", managed="no", devtype="PHYSICAL", contextAware="single-Context")],
    "vnsGraphInst": [_mo("vnsGraphInst", dn="uni/tn-PROD/GraphInst_C-[uni/tn-PROD/brc-C_WEB_TO_APP]-G-"
                         "[uni/tn-PROD/AbsGraph-SG_WEB_INSPECT]-S-[uni/tn-PROD/ctx-VRF_PROD]",
                         graphDn="uni/tn-PROD/AbsGraph-SG_WEB_INSPECT", ctrctDn="uni/tn-PROD/brc-C_WEB_TO_APP",
                         configSt="applied")],
    "vnsRedirectDest": [_mo("vnsRedirectDest", dn="uni/tn-PROD/svcCont/svcRedirectPol-PBR_FW/RedirectDest_ip-[10.255.20.1]",
                            ip="10.255.20.1", mac="00:1B:17:00:01:10", descr="fw-edge-01 ethernet1/3")],
}
_VMM.update(_EDGE)  # served the same way as the VMM classes

_VMM_ENDPOINTS = [
    {"fvCEp": {"attributes": {"mac": mac, "ip": ip, "encap": enc, "lcC": "vmm",
                              "dn": f"uni/tn-PROD/ap-AP_SHOP/epg-{epg}/cep-{mac}"},
               "children": [c for c in (
                   {"fvRsToVm": {"attributes": {"tDn": f"{_VC}/vm-{v}"}}},
                   {"fvRsHyper": {"attributes": {"tDn": f"{_VC}/hv-{h}"}}},
                   {"fvRsCEpToPathEp": {"attributes": {"tDn": path}}} if path else None) if c]}}
    for v, _, st, h, mac, ip, epg, enc, path in _VMS if st == "poweredOn"]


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
    _node(1, 201, "border-leaf-201", "leaf", "N9K-C93600CD-GX", "n9000-16.0(7e)"),
    _node(1, 202, "border-leaf-202", "leaf", "N9K-C93600CD-GX", "n9000-16.0(7e)"),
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


# Synthetic audit log (aaaModLR). Several changes line up with faults, the way they do in real life:
# the BD_APP edit just before F1394, the uplink policy change just before the eth1/49 link-down,
# the PSU redundancy change on DC2 just before the PSU shutdown fault.
_DC1_CHANGES = [
    (dict(minutes=44), "netops-dana", "modification", "uni/infra/hpaths-101_eth1_49",
     "Interface policy changed on node-101 eth1/49", "speed (Old: 100G, New: 40G)"),
    (dict(hours=2, minutes=10), "svc-automation", "creation", "uni/tn-PROD/ap-AP_SHOP/epg-EPG_WEB/rscons-C_WEB_HTTP_DUP",
     "RsCons C_WEB_HTTP_DUP created", "tnVzBrCPName:C_WEB_HTTP_DUP"),
    (dict(hours=6, minutes=3), "admin", "modification", "uni/tn-PROD/BD-BD_APP",
     "BD BD_APP modified", "unicastRoute (Old: no, New: yes)"),
    (dict(hours=6, minutes=4), "admin", "deletion", "uni/tn-PROD/BD-BD_APP/subnet-[10.10.20.1/24]",
     "Subnet 10.10.20.1/24 deleted", "ip:10.10.20.1/24"),
    (dict(days=2, hours=1), "netops-dana", "creation", "uni/tn-PROD/brc-C_ANY_ANY_OLD",
     "Contract C_ANY_ANY_OLD created", "name:C_ANY_ANY_OLD, scope:context"),
]
_DC2_CHANGES = [
    (dict(hours=3, minutes=6), "netops-omer", "modification", "uni/fabric/psuInstP-default",
     "Power supply redundancy policy modified", "adminRdnM (Old: comb, New: ps-rdn)"),
    (dict(days=1, hours=4), "admin", "modification", "uni/fabric/fwgrp-DC2-ALL",
     "Firmware group DC2-ALL modified", "version (Old: n9000-16.0(1h), New: n9000-16.0(3e))"),
]


def _changes(rows) -> list:
    return [_mo("aaaModLR", id=str(9000 + i), created=_iso(_ago(**d)), user=u, ind=ind, affected=dn, descr=descr,
                changeSet=cs, trig="config", sessionId="", severity="info")
            for i, (d, u, ind, dn, descr, cs) in enumerate(rows)]


def _apic_dc2_base(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    if p.endswith("/class/faultInst.json"):
        return _apic_ok([_mo("faultInst", code="F1451", severity="major", lc="raised",
                             dn="topology/pod-1/node-1202/sys/ch/psuslot-2/psu/fault-F1451",
                             descr="Power supply shutdown. (serial number DTM2133012X)",
                             created=_iso(_ago(hours=3)), cause="equipment-offline")])
    if p.endswith("/class/fabricNode.json"):
        return _apic_ok([_mo("fabricNode", **n) for n in _DC2_NODES])
    if p.endswith("/class/fabricPod.json"):
        return _apic_ok([_mo("fabricPod", id="1", dn="topology/pod-1", podType="physical")])
    if p.endswith("/class/fabricHealthTotal.json"):
        return _apic_ok([_mo("fabricHealthTotal", dn="topology/health", cur="97")])
    if p.endswith("/class/fvCEp.json"):
        return _apic_ok([])  # the demo endpoint lives in DC1
    if any(p.endswith(f"/class/{c}.json") for c in _VMM):
        return _apic_ok([])  # no VMM domain in DC2
    if p.endswith("/class/aaaModLR.json"):
        return _apic_ok(_changes(_DC2_CHANGES))
    return _apic_base(request)  # tenants, EPGs, BDs and contracts are stretched: same objects on both sites


apic_handler = apic_paged(_apic_base)
apic_dc2_handler = apic_paged(_apic_dc2_base)


def apic_handler_for(site: str):
    return apic_dc2_handler if site.upper() == "DC2" else apic_handler


# ------------------------------------------------- large synthetic fabric --- #
_LARGE: dict[str, dict[str, list]] = {}


def large_fabric(site: str = "BIG", tenants: int = 25, epgs: int = 10_000, bds: int = 3_000, contracts: int = 2_000,
                 faults: int = 5_000, leaves: int = 400, endpoints: int = 20_000) -> dict[str, list]:
    """A production-sized fabric for scale tests, one per site name: deterministic, so results are repeatable,
    and different per site (names carry the site, sizes vary a little)."""
    if site in _LARGE:
        return _LARGE[site]
    rnd = random.Random(f"mamba-{site}")
    pfx = site.lower()
    # each site runs its own release (like real separate APIC clusters), so cross-site checks have something to see
    rel = ("n9000-16.0(7e)", "n9000-16.1(2f)", "n9000-16.0(9d)")[sum(map(ord, site)) % 3]
    tn = [f"TN-{i:02d}" for i in range(tenants)]
    nodes = [_node(1, i + 1, f"{pfx}-apic{i + 1}", "controller", "APIC-SERVER-M4", "6.0(7e)") for i in range(3)]
    nodes += [_node(1 + i % 2, 1000 + i, f"{pfx}-spine-{1000 + i}", "spine", "N9K-C9364C-GX", rel)
              for i in range(8)]
    nodes += [_node(1 + i % 2, 100 + i, f"{pfx}-leaf-{100 + i}", "leaf", "N9K-C93180YC-FX3",
                    "n9000-16.0(3e)" if i % 50 == 0 else rel, "inactive" if i % 97 == 0 else "active")
              for i in range(leaves)]
    epg_mos, bd_mos, c_mos, prov, cons, f_mos, ep_mos = [], [], [], [], [], [], []
    for i in range(epgs):
        t = tn[i % tenants]
        epg_mos.append(_mo("fvAEPg", name=f"EPG_{i:05d}", dn=f"uni/tn-{t}/ap-AP_{i % 40:02d}/epg-EPG_{i:05d}",
                           pcEnfPref="enforced" if i % 7 == 0 else "unenforced"))
    for i in range(bds):
        t = tn[i % tenants]
        bd_mos.append(_mo("fvBD", name=f"BD_{i:05d}", dn=f"uni/tn-{t}/BD-BD_{i:05d}", unicastRoute="yes",
                          arpFlood="yes" if i % 11 == 0 else "no", unkMacUcastAct="proxy",
                          limitIpLearnToSubnets="yes"))
    for i in range(contracts):
        t = tn[i % tenants]
        name = f"C_{i:05d}"
        c_mos.append({"vzBrCP": {"attributes": {"name": name, "dn": f"uni/tn-{t}/brc-{name}", "scope": "context"},
                                 "children": [{"vzSubj": {"attributes": {"name": "s"}, "children": [
                                     {"vzRsSubjFiltAtt": {"attributes": {"tnVzFilterName": f"F_{i % 60}"}}}]}}]}})
        a, b = rnd.randrange(epgs), rnd.randrange(epgs)
        prov.append(_mo("fvRsProv", tnVzBrCPName=name, dn=epg_mos[a]["fvAEPg"]["attributes"]["dn"] + f"/rsprov-{name}"))
        if i % 13:
            cons.append(_mo("fvRsCons", tnVzBrCPName=name,
                            dn=epg_mos[b]["fvAEPg"]["attributes"]["dn"] + f"/rscons-{name}"))
    for i in range(faults):
        n = nodes[3 + 8 + rnd.randrange(leaves)]
        sev = "critical" if i % 25 == 0 else "major" if i % 3 else "minor"
        f_mos.append(_mo("faultInst", code=f"F{1000 + i % 300}", severity=sev,
                         lc="raised", dn=f"{n['dn']}/sys/phys-[eth1/{i % 48 + 1}]/phys/fault-F{1000 + i % 300}",
                         descr="Port is down, reason:linkDown", created=_iso(_ago(minutes=i)),
                         cause="interface-physical-down"))
    for i in range(endpoints):
        epg = epg_mos[i % epgs]["fvAEPg"]["attributes"]["dn"]
        ep_mos.append(_mo("fvCEp", mac=f"00:50:56:{i >> 16 & 255:02X}:{i >> 8 & 255:02X}:{i & 255:02X}",
                          ip=f"10.{100 + i // 65536}.{i // 256 % 256}.{i % 256}", encap=f"vlan-{100 + i % 3000}",
                          dn=f"{epg}/cep-00:50:56:{i >> 16 & 255:02X}:{i >> 8 & 255:02X}:{i & 255:02X}"))
    ctx_mos = [_mo("fvCtx", name=f"VRF_{t}_{j}", dn=f"uni/tn-{t}/ctx-VRF_{t}_{j}") for t in tn for j in range(3)]
    rsctx, subnets = [], []
    for i, bd in enumerate(bd_mos):
        t, dn = tn[i % tenants], bd["fvBD"]["attributes"]["dn"]
        v = f"VRF_{t}_{i // tenants % 3}"
        rsctx.append(_mo("fvRsCtx", dn=f"{dn}/rsctx", tnFvCtxName=v, tDn=f"uni/tn-{t}/ctx-{v}"))
        ip = f"10.{i // 256}.{i % 256}.1/24"
        subnets.append(_mo("fvSubnet", dn=f"{dn}/subnet-[{ip}]", ip=ip, scope="public"))
    _LARGE[site] = dict(fvCtx=ctx_mos, fvRsCtx=rsctx, fvSubnet=subnets, fabricNode=[_mo("fabricNode", **n) for n in nodes], fvAEPg=epg_mos, fvBD=bd_mos,
                        vzBrCP=c_mos, fvRsProv=prov, fvRsCons=cons, faultInst=f_mos, fvCEp=ep_mos,
                        fvTenant=[_mo("fvTenant", name=t, dn=f"uni/tn-{t}") for t in tn])
    return _LARGE[site]


# A small evaluator for the APIC query-target-filter syntax the connectors use (eq, ne, wcard, gt, lt, and,
# or), so the simulator filters on the server side like a real APIC: a filtered query returns little data.
_CALL = re.compile(r"\s*(\w+)\(")


def _parse_filter(expr: str, i: int = 0):
    m = _CALL.match(expr, i)
    if not m:
        raise ValueError(f"bad filter at {i}: {expr!r}")
    op, i = m.group(1), m.end()
    args: list = []
    while True:
        while expr[i] in " ,":
            i += 1
        if expr[i] == ")":
            return (op, args), i + 1
        if expr[i] == '"':
            j = expr.index('"', i + 1)
            args.append(expr[i + 1:j])
            i = j + 1
        elif _CALL.match(expr, i):
            sub, i = _parse_filter(expr, i)
            args.append(sub)
        else:
            j = i
            while expr[j] not in ",)":
                j += 1
            args.append(expr[i:j].strip())
            i = j


def _match(node, attrs: dict) -> bool:
    op, args = node
    if op == "and":
        return all(_match(a, attrs) for a in args)
    if op == "or":
        return any(_match(a, attrs) for a in args)
    if op == "not":
        return not _match(args[0], attrs)
    value = str(attrs.get(args[0].split(".", 1)[-1], ""))
    want = args[1] if len(args) > 1 else ""
    return {"eq": value == want, "ne": value != want, "wcard": want.lower() in value.lower(),
            "gt": value > want, "lt": value < want}.get(op, True)


def apic_filter(items: list, expr: str | None) -> list:
    if not expr:
        return items
    tree, _ = _parse_filter(expr)
    return [it for it in items if _match(tree, next(iter(it.values())).get("attributes", {}))]


def apic_large_handler_for(site: str = "BIG"):
    def base(request: httpx.Request) -> httpx.Response:
        cls = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        data = large_fabric(site)
        if request.url.path.startswith("/api/node/class/") and cls in data:
            return _apic_ok(apic_filter(data[cls], request.url.params.get("query-target-filter")))
        return _apic_base(request)
    return apic_paged(base)


apic_large_handler = apic_large_handler_for("BIG")


def _apic_ok(items: list) -> httpx.Response:
    return httpx.Response(200, json={"totalCount": str(len(items)), "imdata": items})


# ------------------------------------------------------------------- Avi --- #
_AVI_POOLS = [
    ("pool-1", "pool-shop-web",
     [{"ip": {"addr": "10.10.10.11"}, "enabled": True}, {"ip": {"addr": "10.10.10.12"}, "enabled": True}],
     {"oper_status": {"state": "OPER_UP"}, "num_servers_up": 2, "num_servers": 2}),
    ("pool-2", "pool-payments", [{"ip": {"addr": "10.10.30.5"}, "enabled": True}],
     {"oper_status": {"state": "OPER_DOWN"}, "num_servers_up": 0, "num_servers": 1}),
    ("pool-3", "pool-intranet",
     [{"ip": {"addr": "10.10.40.7"}, "enabled": True}, {"ip": {"addr": "10.10.40.8"}, "enabled": False}],
     {"oper_status": {"state": "OPER_UP"}, "num_servers_up": 1, "num_servers": 2}),
]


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
        # Like Avi 22.1.x: the inventory carries name + runtime only, no server list (see /api/pool).
        return httpx.Response(200, json={"count": 3, "results": [
            {"uuid": u, "config": {"name": n}, "runtime": rt} for u, n, _, rt in _AVI_POOLS]})
    if p == "/api/pool":
        return httpx.Response(200, json={"count": 3, "results": [
            {"uuid": u, "name": n, "servers": srv} for u, n, srv, _ in _AVI_POOLS]})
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
    if p == "/api/alertmanager/grafana/api/v2/alerts":
        return httpx.Response(200, json=[
            {"fingerprint": "g-1a2b", "status": {"state": "active"},
             "labels": {"alertname": "BGP session down", "severity": "critical", "device": "border-leaf-201",
                        "peer": "172.16.0.1"},
             "annotations": {"summary": "BGP peer 172.16.0.1 down on border-leaf-201"},
             "startsAt": _iso(_ago(minutes=6))},
            {"fingerprint": "g-3c4d", "status": {"state": "active"},
             "labels": {"alertname": "Interface errors", "severity": "warning", "device": "leaf-103"},
             "annotations": {"summary": "CRC errors rising on eth1/7"}, "startsAt": _iso(_ago(minutes=2))},
            {"fingerprint": "g-5e6f", "status": {"state": "active"},
             "labels": {"alertname": "Uplink down", "severity": "major", "device": "leaf-101", "interface": "eth1/49",
                        "site": "DC1"},
             "annotations": {"summary": "Uplink eth1/49 on leaf-101 is down"}, "startsAt": _iso(_ago(minutes=41))},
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


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def avi_handler_for(version: str = "22.1.6", tag: str = ""):
    """An Avi controller on `version` that checks X-Avi-Version like a real one: /api/initial-data answers
    without it, everything else needs it, and a version newer than the controller is refused (400).
    `tag` makes a second controller's objects distinct (names and uuids prefixed)."""
    def rename(v):
        if isinstance(v, list):
            return [rename(x) for x in v]
        if not isinstance(v, dict):
            return v
        out = {k: rename(x) for k, x in v.items()}
        for k in ("uuid", "name"):
            if isinstance(out.get(k), str) and not out[k].startswith(("user-", "role-", "mamba")):
                out[k] = f"{tag}-{out[k]}"
        if isinstance(out.get("pool_ref"), str):
            out["pool_ref"] = out["pool_ref"].replace("/api/pool/", f"/api/pool/{tag}-")
        return out

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/initial-data":
            return httpx.Response(200, json={"version": {"Version": version, "build": 9191}})
        asked = request.headers.get("x-avi-version")
        if not asked:
            return httpx.Response(400, json={"error": "X-Avi-Version header is required"})
        if _ver(asked) > _ver(version):
            return httpx.Response(400, json={"error": f"Invalid version {asked}: controller runs {version}"})
        if tag and p.startswith(f"/api/pool/{tag}-"):
            request = httpx.Request("GET", request.url.copy_with(path=p.replace(f"/api/pool/{tag}-", "/api/pool/")))
        resp = avi_handler(request)
        if not tag or resp.status_code != 200:
            return resp
        return httpx.Response(200, json=rename(resp.json()))
    return handler


def mock(handler) -> httpx.AsyncBaseTransport:
    return httpx.MockTransport(handler)


# ------------------------------------------------------------------- NDO --- #
# NDO manages the shop application, stretched across DC1 and DC2. EPG_PAYMENTS is in the template but was
# never deployed; EPG_LEGACY was made by hand on the APICs; BD_APP was dropped from the template but the
# APIC still carries NDO's annotation (orphan). Shapes follow the NDO 4.x REST API.
_NDO_SITES = [{"id": "s-dc1", "name": "DC1", "urls": ["https://apic-dc1.corp"]},
              {"id": "s-dc2", "name": "DC2", "urls": ["https://apic-dc2.corp"]}]
_NDO_TENANTS = [{"id": "t-prod", "name": "PROD", "displayName": "PROD"}]
_NDO_SCHEMA = {
    "id": "sch-shop", "displayName": "Shop", "templates": [{
        "name": "Shop_Stretched", "displayName": "Shop-Stretched", "tenantId": "t-prod",
        "anps": [{"name": "AP_SHOP", "epgs": [{"name": n, "bdRef": "/schemas/sch-shop/templates/Shop_Stretched/bds/BD_WEB"}
                                             for n in ("EPG_WEB", "EPG_APP", "EPG_DB", "EPG_PAYMENTS")]}],
        "bds": [{"name": "BD_WEB", "vrfRef": "/schemas/sch-shop/templates/Shop_Stretched/vrfs/VRF_PROD"}],
        "vrfs": [{"name": "VRF_PROD"}],
        "contracts": [{"name": "C_WEB_TO_APP"}],
        "externalEpgs": [],
    }],
    "sites": [{"siteId": "s-dc1", "templateName": "Shop_Stretched"}, {"siteId": "s-dc2", "templateName": "Shop_Stretched"}],
}


def ndo_handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path.rstrip("/")
    if p == "/mso/api/v1/sites":
        return httpx.Response(200, json={"sites": _NDO_SITES})
    if p == "/mso/api/v1/tenants":
        return httpx.Response(200, json={"tenants": _NDO_TENANTS})
    if p == "/mso/api/v1/schemas/list-identity":
        return httpx.Response(200, json={"schemas": [{"id": _NDO_SCHEMA["id"], "displayName": "Shop",
                                                      "templates": [{"name": "Shop_Stretched", "tenantId": "t-prod"}]}]})
    if p == "/mso/api/v1/schemas/sch-shop":
        return httpx.Response(200, json=_NDO_SCHEMA)
    return httpx.Response(404, json={"code": 404, "message": "not found"})


__all__ = ["APIC_DEMO_SITES", "ndo_handler", "apic_handler", "apic_handler_for", "apic_dc2_handler", "apic_large_handler",
           "apic_large_handler_for", "apic_filter",
           "large_fabric", "apic_paged", "avi_handler", "grafana_handler", "mock", "json"]
