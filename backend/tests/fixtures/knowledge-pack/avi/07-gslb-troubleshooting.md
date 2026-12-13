---
title: "Avi GSLB Troubleshooting"
vendor: VMware / Broadcom
product: Avi Load Balancer
version: "31.1"
doc_type: troubleshooting
---

# Avi GSLB Troubleshooting

## GSLB site shows as down

When a GSLB follower site is marked down, check reachability between the leader and follower controllers and
the health monitor used by the GSLB service. A site in maintenance mode is skipped by DNS answers.
