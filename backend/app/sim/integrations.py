"""Synthetic data for the shipped integration templates (app/integrations/templates), so every template is
exercised end to end off-site: in-process (MAMBA_INTEGRATIONS_SIM=inproc) or over HTTPS on the simulator's
port 8447 (MAMBA_INTEGRATIONS_SIM=https://sim:8447). Hand-written, consistent with the ACI/Avi fixtures
(the same web/app/db tiers, payments VIP, leaves 101/102, border leaves 201/202). Never recorded data.

Paths are /<integration name>/<the real API path>. Only GET is answered; anything else is refused (the
template client is GET-only anyway).
"""

from __future__ import annotations

import re
from typing import Any

import httpx

NETBOX_DEVICES = [
    {"id": i, "name": n, "site": {"name": site}, "rack": {"name": rack}, "role": {"name": role},
     "platform": {"name": plat}, "status": {"value": st}, "primary_ip": {"address": ip}}
    for i, (n, site, rack, role, plat, st, ip) in enumerate([
        ("leaf-101", "DC1", "R01", "aci-leaf", "nx-os-aci", "active", "10.0.0.101/32"),
        ("leaf-102", "DC1", "R01", "aci-leaf", "nx-os-aci", "active", "10.0.0.102/32"),
        ("border-leaf-201", "DC1", "R02", "aci-border-leaf", "nx-os-aci", "active", "10.0.0.201/32"),
        ("border-leaf-202", "DC1", "R02", "aci-border-leaf", "nx-os-aci", "active", "10.0.0.202/32"),
        ("spine-1001", "DC1", "R03", "aci-spine", "nx-os-aci", "active", "10.0.1.1/32"),
        ("leaf-301", "DC2", "R11", "aci-leaf", "nx-os-aci", "active", "10.1.0.101/32"),
        ("avi-se-01", "DC1", "R05", "load-balancer", "avi-se", "active", "10.10.30.11/24"),
        ("bigip-01", "DC1", "R05", "load-balancer", "tmos", "active", "10.10.30.21/24"),
        ("bigip-02", "DC1", "R06", "load-balancer", "tmos", "active", "10.10.30.22/24"),
        ("fw-edge-01", "DC1", "R07", "firewall", "pan-os", "active", "10.255.0.1/30"),
        ("old-leaf-109", "DC1", "R09", "aci-leaf", "nx-os-aci", "decommissioning", "10.0.0.109/32"),
    ], start=1)]
NETBOX_PREFIXES = [
    {"prefix": p, "vrf": {"name": vrf}, "vlan": {"vid": vlan}, "scope": {"name": "DC1"}, "status": {"value": "active"},
     "description": d}
    for p, vrf, vlan, d in [("10.10.20.0/24", "PROD", 120, "Shop web tier (EPG_WEB)"),
                            ("10.10.21.0/24", "PROD", 121, "Shop app tier (EPG_APP)"),
                            ("10.10.22.0/24", "PROD", 122, "Shop db tier (EPG_DB)"),
                            ("10.10.30.0/24", "MGMT", 130, "Load balancer data/mgmt"),
                            ("10.255.0.0/30", "WAN", None, "DC1 edge transit")]]

F5 = {
    "/mgmt/tm/ltm/virtual": {"items": [
        {"name": "vs_shop_https", "partition": "Common", "destination": "/Common/10.20.0.50:443",
         "pool": "/Common/web_pool", "ipProtocol": "tcp", "enabled": True},
        {"name": "vs_legacy_crm", "partition": "Common", "destination": "/Common/10.20.0.60:80",
         "pool": "/Common/crm_pool", "ipProtocol": "tcp", "disabled": True, "description": "to retire Q1"}]},
    "/mgmt/tm/ltm/pool": {"items": [
        {"name": "web_pool", "partition": "Common", "loadBalancingMode": "least-connections-member",
         "monitor": "/Common/https", "minActiveMembers": 0, "membersReference": {"items": [
             {"name": "10.10.20.15:443", "address": "10.10.20.15", "state": "up"},
             {"name": "10.10.20.16:443", "address": "10.10.20.16", "state": "down"}]}},
        {"name": "crm_pool", "partition": "Common", "loadBalancingMode": "round-robin", "monitor": "/Common/http",
         "membersReference": {"items": [{"name": "10.10.40.10:80", "address": "10.10.40.10", "state": "up"}]}}]},
    "/mgmt/tm/ltm/pool/~Common~web_pool/members": {"items": [
        {"name": "10.10.20.15:443", "address": "10.10.20.15", "state": "up", "session": "monitor-enabled",
         "monitor": "default"},
        {"name": "10.10.20.16:443", "address": "10.10.20.16", "state": "down", "session": "monitor-enabled",
         "monitor": "default"}]},
    "/mgmt/tm/ltm/pool/~Common~crm_pool/members": {"items": [
        {"name": "10.10.40.10:80", "address": "10.10.40.10", "state": "up", "session": "monitor-enabled",
         "monitor": "default"}]},
    "/mgmt/tm/sys/file/ssl-cert": {"items": [
        {"name": "shop.corp.local.crt", "partition": "Common", "subject": "CN=shop.corp.local",
         "expirationString": "Jan 20 12:00:00 2027 GMT", "issuer": "CN=Corp Issuing CA"},
        {"name": "default.crt", "partition": "Common", "subject": "CN=localhost.localdomain",
         "expirationString": "Mar  1 00:00:00 2034 GMT", "issuer": "CN=localhost.localdomain"}]},
    "/mgmt/tm/cm/device": {"items": [
        {"name": "bigip-01.corp.local", "failoverState": "active", "version": "17.1.1", "build": "0.0.2",
         "managementIp": "10.10.30.21", "haCapacity": 0},
        {"name": "bigip-02.corp.local", "failoverState": "standby", "version": "17.1.1", "build": "0.0.2",
         "managementIp": "10.10.30.22", "haCapacity": 0}]},
}


def _members(*m: str) -> dict:
    return {"member": list(m)}


PANOS_RULES = [
    {"@name": "allow-shop-web", "from": _members("untrust"), "to": _members("dmz"), "source": _members("any"),
     "destination": _members("vip-shop"), "application": _members("ssl", "web-browsing"),
     "service": _members("application-default"), "action": "allow", "disabled": "no"},
    {"@name": "web-to-app", "from": _members("dmz"), "to": _members("trust"), "source": _members("net-web"),
     "destination": _members("net-app"), "application": _members("any"), "service": _members("tcp-8443"),
     "action": "allow", "disabled": "no"},
    {"@name": "temp-any-any-vendor", "from": _members("vpn"), "to": _members("trust"), "source": _members("any"),
     "destination": _members("any"), "application": _members("any"), "service": _members("any"),
     "action": "allow", "disabled": "no"},
    {"@name": "deny-all", "from": _members("any"), "to": _members("any"), "source": _members("any"),
     "destination": _members("any"), "application": _members("any"), "service": _members("any"),
     "action": "deny", "disabled": "no"}]
PANOS = {
    "/restapi/v10.2/Policies/SecurityRules": PANOS_RULES,
    "/restapi/v10.2/Policies/NatRules": [
        {"@name": "shop-vip-dnat", "from": _members("untrust"), "to": _members("untrust"),
         "source": _members("any"), "destination": _members("pub-shop"),
         "destination-translation": {"translated-address": "10.20.0.50"}, "disabled": "no"}],
    # the firewall's side of the fabric edge: BGP to both border leaves over L3Out sub-interfaces, a PBR leg
    "/restapi/v10.2/Network/EthernetInterfaces": [
        {"@name": "ethernet1/1", "comment": "to border-leaf-201 eth1/48 (L3O_FW_EDGE)", "layer3": {"units": {"entry": [
            {"@name": "ethernet1/1.100", "tag": "100", "ip": {"entry": [{"@name": "10.255.10.2/30"}]}}]}}},
        {"@name": "ethernet1/2", "comment": "to border-leaf-202 eth1/48 (L3O_FW_EDGE)", "layer3": {"units": {"entry": [
            {"@name": "ethernet1/2.100", "tag": "100", "ip": {"entry": [{"@name": "10.255.10.6/30"}]}}]}}},
        {"@name": "ethernet1/3", "comment": "PBR leg (ACI svcRedirectPol PBR_FW)",
         "layer3": {"ip": {"entry": [{"@name": "10.255.20.1/24"}]}}},
        {"@name": "ethernet1/4", "comment": "internet", "layer3": {"ip": {"entry": [{"@name": "198.51.100.2/29"}]}}}],
    "/restapi/v10.2/Network/Zones": [
        {"@name": "untrust", "network": {"layer3": _members("ethernet1/4")}},
        {"@name": "fabric", "network": {"layer3": _members("ethernet1/1.100", "ethernet1/2.100")}},
        {"@name": "fabric-pbr", "network": {"layer3": _members("ethernet1/3")}}],
    "/restapi/v10.2/Network/VirtualRouters": [
        {"@name": "vr-fabric", "interface": _members("ethernet1/1.100", "ethernet1/2.100",
                                                        "ethernet1/3", "ethernet1/4"),
         "protocol": {"bgp": {"enable": "yes", "router-id": "10.255.0.1", "local-as": "65010", "peer-group": {"entry": [
             {"@name": "aci-border", "type": {"ebgp": {}}, "peer": {"entry": [
                 {"@name": "border-leaf-201", "peer-as": "65001", "peer-address": {"ip": "10.255.10.1"},
                  "local-address": {"interface": "ethernet1/1.100"}},
                 {"@name": "border-leaf-202", "peer-as": "65001", "peer-address": {"ip": "10.255.10.5"},
                  "local-address": {"interface": "ethernet1/2.100"}}]}}]}}}}],
    "/restapi/v10.2/Objects/Addresses": [
        {"@name": "vip-shop", "ip-netmask": "10.20.0.50/32", "description": "Shop VIP (F5)"},
        {"@name": "net-web", "ip-netmask": "10.10.20.0/24"}, {"@name": "net-app", "ip-netmask": "10.10.21.0/24"},
        {"@name": "pub-shop", "ip-netmask": "198.51.100.10/32"}],
}

FORTIGATE = {
    "/api/v2/cmdb/firewall/policy": [
        {"policyid": 1, "name": "branch-to-dc", "srcintf": [{"name": "ipsec-branch"}], "dstintf": [{"name": "port2"}],
         "srcaddr": [{"name": "branch-lan"}], "dstaddr": [{"name": "dc-shop"}], "service": [{"name": "HTTPS"}],
         "action": "accept", "status": "enable", "nat": "disable"},
        {"policyid": 7, "name": "old-ftp", "srcintf": [{"name": "port1"}], "dstintf": [{"name": "port2"}],
         "srcaddr": [{"name": "all"}], "dstaddr": [{"name": "ftp-srv"}], "service": [{"name": "FTP"}],
         "action": "accept", "status": "disable", "nat": "disable"}],
    "/api/v2/cmdb/system/interface": [
        {"name": "port1", "ip": "203.0.113.2 255.255.255.252", "status": "up", "type": "physical", "vdom": "root"},
        {"name": "port2", "ip": "10.255.1.1 255.255.255.252", "status": "up", "type": "physical", "vdom": "root"},
        {"name": "ipsec-branch", "ip": "0.0.0.0 0.0.0.0", "status": "up", "type": "tunnel", "vdom": "root"}],
    "/api/v2/monitor/router/ipv4": [
        {"ip_mask": "0.0.0.0/0", "gateway": "203.0.113.1", "interface": "port1", "type": "static", "distance": 10,
         "metric": 0},
        {"ip_mask": "10.10.0.0/16", "gateway": "10.255.1.2", "interface": "port2", "type": "bgp", "distance": 20,
         "metric": 0}],
}

INFOBLOX = {
    "/wapi/v2.12/record:a": [
        {"name": "shop.corp.local", "ipv4addr": "10.20.0.50", "view": "internal"},
        {"name": "payments.corp.local", "ipv4addr": "10.20.0.70", "view": "internal"},
        {"name": "app01.corp.local", "ipv4addr": "10.10.21.11", "view": "internal", "comment": "Shop app tier"}],
    "/wapi/v2.12/network": [
        {"network": "10.10.20.0/24", "comment": "Shop web tier", "network_view": "default"},
        {"network": "10.10.21.0/24", "comment": "Shop app tier", "network_view": "default"},
        {"network": "10.10.22.0/24", "comment": "Shop db tier", "network_view": "default"}],
    "/wapi/v2.12/ipv4address": [
        {"ip_address": "10.10.20.15", "status": "USED", "names": ["web01.corp.local"],
         "mac_address": "00:50:56:aa:bb:01", "types": ["A", "FA"], "network": "10.10.20.0/24"},
        {"ip_address": "10.10.20.16", "status": "USED", "names": ["web02.corp.local"],
         "mac_address": "00:50:56:aa:bb:02", "types": ["A"], "network": "10.10.20.0/24"}],
}

ISE = {
    "/ers/config/networkdevice": [{"name": n, "id": f"nd-{i}", "description": d} for i, (n, d) in enumerate([
        ("leaf-101", "ACI leaf DC1"), ("border-leaf-201", "ACI border leaf DC1"), ("branch-sw-07", "Branch 7 access"),
    ])],
    "/ers/config/endpoint": [{"name": "00:50:56:AA:BB:01", "id": "ep-1", "description": "web01"},
                             {"name": "00:50:56:AA:BB:02", "id": "ep-2", "description": "web02"}],
}

PROM = {
    "/api/v1/alerts": {"status": "success", "data": {"alerts": [
        {"labels": {"alertname": "InterfaceErrorsHigh", "severity": "warning",
                    "instance": "border-leaf-201:eth1/49"}, "state": "firing", "activeAt": "2026-12-10T08:12:00Z",
         "annotations": {"summary": "CRC errors rising on uplink"}},
        {"labels": {"alertname": "TargetDown", "severity": "critical", "instance": "bigip-02:9100"},
         "state": "firing", "activeAt": "2026-12-10T09:40:00Z", "annotations": {"summary": "exporter not scraped"}}]}},
    "/api/v1/targets": {"status": "success", "data": {"activeTargets": [
        {"labels": {"job": "node", "instance": "bigip-01:9100"}, "health": "up", "lastError": "",
         "lastScrape": "2026-12-10T10:00:00Z"},
        {"labels": {"job": "node", "instance": "bigip-02:9100"}, "health": "down",
         "lastError": "context deadline exceeded", "lastScrape": "2026-12-10T10:00:00Z"}]}},
}

SNOW = {
    "/api/now/table/incident": [
        {"number": "INC0012031", "short_description": "Shop checkout slow for some users", "priority": "2 - High",
         "state": "In Progress", "cmdb_ci": "vs-shop-web", "assignment_group": "Mamba",
         "opened_at": "2026-12-10 09:05"},
        {"number": "INC0012044", "short_description": "Branch 7 cannot reach CRM", "priority": "3 - Moderate",
         "state": "New", "cmdb_ci": "crm", "assignment_group": "Service Desk", "opened_at": "2026-12-10 10:20"}],
    "/api/now/table/change_request": [
        {"number": "CHG0004410", "short_description": "Add EPG_PAYMENTS to Shop_Stretched template (NDO)",
         "state": "Scheduled", "risk": "Moderate", "start_date": "2026-12-14 22:00", "end_date": "2026-12-15 01:00",
         "cmdb_ci": "ndo", "assignment_group": "Mamba"},
        {"number": "CHG0004398", "short_description": "Replace optic on border-leaf-201 eth1/49",
         "state": "Implement", "risk": "Low", "start_date": "2026-12-10 22:00", "end_date": "2026-12-10 23:00",
         "cmdb_ci": "border-leaf-201", "assignment_group": "Mamba"}],
    "/api/now/table/cmdb_ci": [
        {"name": "border-leaf-201", "sys_class_name": "IP Switch", "ip_address": "10.0.0.201", "location": "DC1 R02",
         "support_group": "Mamba", "operational_status": "Operational"},
        {"name": "bigip-02", "sys_class_name": "Load Balancer", "ip_address": "10.10.30.22", "location": "DC1 R06",
         "support_group": "Mamba", "operational_status": "Operational"}],
}

K8S = {
    "/api/v1/nodes": {"items": [
        {"metadata": {"name": f"k8s-w{i}"}, "status": {"nodeInfo": {"kubeletVersion": "v1.30.4"},
                                                       "addresses": [{"address": f"10.10.50.{10 + i}"}],
                                                       "conditions": [{"type": "Ready", "status": ready}]}}
        for i, ready in ((1, "True"), (2, "True"), (3, "False"))]},
    "/api/v1/pods": {"items": [
        {"metadata": {"namespace": "shop", "name": "checkout-7f9c-x2"}, "spec": {"nodeName": "k8s-w3"},
         "status": {"phase": "Pending", "reason": "Unschedulable"}}]},
    "/api/v1/events": {"items": [
        {"involvedObject": {"kind": "Node", "namespace": "", "name": "k8s-w3"}, "reason": "NodeNotReady",
         "message": "Node k8s-w3 status is now: NodeNotReady", "count": 4, "lastTimestamp": "2026-12-10T09:58:00Z"}]},
}


def _contains(item: Any, needle: str) -> bool:
    import json

    return needle.lower() in json.dumps(item, ensure_ascii=False).lower()


def _filter(items: list, params: httpx.QueryParams) -> list:
    """Enough of each API's filter syntax for the templates' parameters."""
    for k, v in params.multi_items():
        if not v or k in ("limit", "size", "expandSubcollections", "$select", "location", "vsys", "vdom", "state",
                          "_max_results", "fieldSelector", "sysparm_display_value", "sysparm_limit",
                          "sysparm_fields"):
            continue
        if k == "filter":  # ISE: name.CONTAINS.x / mac.EQ.x
            v = v.split(".", 2)[-1]
        elif k == "sysparm_query":  # ServiceNow: fooLIKEbar^...
            likes = re.findall(r"LIKE([^\^]+)", v)
            if not likes:
                continue
            v = likes[0]
        elif k == "comment~":
            items = [i for i in items if v.lower() in str(i.get("comment", "")).lower()]
            continue
        elif k == "ip_address":
            items = [i for i in items if i.get("ip_address") == v]
            continue
        items = [i for i in items if _contains(i, v)]
    return items


def _prom_query(expr: str) -> dict:
    up = [("bigip-01:9100", "1"), ("bigip-02:9100", "0"), ("k8s-w1:9100", "1"), ("k8s-w3:9100", "1")]
    rows = [{"metric": {"__name__": "up", "instance": i, "job": "node"}, "value": [1765360800, v]} for i, v in up]
    if "== 0" in expr:
        rows = [r for r in rows if r["value"][1] == "0"]
    return {"status": "success", "data": {"resultType": "vector", "result": rows}}


def handler(request: httpx.Request) -> httpx.Response:
    if request.method != "GET":
        return httpx.Response(405, json={"error": "simulator: read-only"})
    parts = request.url.path.lstrip("/").split("/", 1)
    system, path = parts[0], "/" + (parts[1] if len(parts) > 1 else "")
    p = request.url.params
    body: Any = None
    if system == "netbox":
        m = re.match(r"^/api/dcim/devices/(\d+)/$", path)
        if m:
            body = next((d for d in NETBOX_DEVICES if d["id"] == int(m.group(1))), None)
            if body is None:
                return httpx.Response(404, json={"detail": "Not found."})
        elif path == "/api/dcim/devices/":
            items = _filter(NETBOX_DEVICES, p)
            body = {"count": len(items), "results": items}
        elif path == "/api/ipam/prefixes/":
            items = NETBOX_PREFIXES
            if p.get("contains"):
                ip = p["contains"].rsplit(".", 1)[0] + "."
                items = [x for x in items if x["prefix"].startswith(ip)]
            items = _filter(items, httpx.QueryParams({k: v for k, v in p.items() if k != "contains"}))
            body = {"count": len(items), "results": items}
    elif system == "f5":
        body = F5.get(path)
    elif system == "panos" and path in PANOS:
        items = PANOS[path]
        if p.get("name"):
            items = [i for i in items if i["@name"] == p["name"]]
        body = {"@status": "success", "result": {"@count": str(len(items)), "entry": items}}
    elif system == "fortigate" and path in FORTIGATE:
        body = {"http_method": "GET", "status": "success", "results": FORTIGATE[path]}
    elif system == "infoblox" and path in INFOBLOX:
        items = INFOBLOX[path]
        if p.get("name~"):
            items = [i for i in items if re.search(p["name~"], i["name"])]
        body = _filter(items, httpx.QueryParams({k: v for k, v in p.items() if k != "name~"}))
    elif system == "ise" and path in ISE:
        items = _filter(ISE[path], p)
        body = {"SearchResult": {"total": len(items), "resources": items}}
    elif system == "prometheus":
        body = _prom_query(p.get("query", "")) if path == "/api/v1/query" else PROM.get(path)
    elif system == "servicenow" and path in SNOW:
        body = {"result": _filter(SNOW[path], p)}
    elif system == "k8s":
        body = K8S.get(path)
    if body is None:
        return httpx.Response(404, json={"error": f"simulator: no data for {system}{path}"})
    return httpx.Response(200, json=body)
