---
title: "Troubleshoot ACI Fault Codes (TCA / Hardware Counters)"
vendor: Cisco
product: Cisco ACI / APIC
version: 5.x / 6.x
doc_type: troubleshooting
source_url: "https://example.invalid/aci-fault-codes"
---

# Troubleshoot ACI Fault Codes (TCA / Hardware Counters)

<!-- Source: https://example.invalid/aci-fault-codes -->

## Fault F199144

A threshold crossing alert raised when external subnet prefix entries usage on a leaf goes above 90%.
Reduce the routes learned through the L3Out or move them to another border leaf pair.

```
# this is a comment inside a code block, not a heading
show system internal epm prefix count
```

## Fault F93241

Raised when the policy CAM usage on a leaf is above threshold. Check contracts with many filter entries.
