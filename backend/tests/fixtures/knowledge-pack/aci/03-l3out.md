---
title: "Layer 3 Outside (L3Out) networking"
vendor: Cisco
product: Cisco ACI / APIC
version: 6.1(x)
doc_type: config guide
---

# Layer 3 Outside (L3Out) networking

## BGP peering on border leaves

An L3Out connects the fabric to external routers. Border leaves peer with the external routers over BGP or OSPF,
and routes are redistributed into the fabric with MP-BGP.

## Route control

Use route maps to control which tenant subnets are advertised to the outside world.
