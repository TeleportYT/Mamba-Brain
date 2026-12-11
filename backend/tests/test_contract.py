"""The on-prem contract test must work, and its report must never carry fabric data."""

import json

import httpx

from app import contract


async def test_contract_report_has_no_fabric_data():
    rows = await contract.run()  # demo fixtures: both APIC sites, Avi, Grafana (stub LLM)
    assert not [r for r in rows if r.status == contract.FAIL], contract.render(rows)
    systems = {r.system for r in rows}
    assert {"apic:DC1", "apic:DC2", "avi", "grafana"} <= systems
    epgs = next(r for r in rows if r.system == "apic:DC1" and r.check == "EPGs")
    assert epgs.count == 4
    text = contract.render(rows) + json.dumps([r.__dict__ for r in rows])
    for secret in ("EPG_WEB", "uni/", "tn-", "10.0.", "leaf-102", "apic-dc1.demo", "BD_APP", "vs-shop"):
        assert secret not in text, f"report leaked {secret!r}"


async def test_contract_errors_never_echo_hosts():
    def boom(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] for apic-secret.corp.local", request=request)

    async def fn():
        async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as c:
            await c.get("https://apic-secret.corp.local/api")

    row = await contract._run("apic:X", "EPGs", fn)
    assert row.status == contract.FAIL and "certificate" in row.note and "corp.local" not in row.note


def test_empty_field_detection():
    items = [{"name": "a", "version": ""}, {"name": "b", "version": ""}]
    assert contract.empty_fields(items, ["name", "version"]) == {"version": 2}
