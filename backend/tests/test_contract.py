"""The on-prem contract test must work, and its report must never carry fabric data."""

import json

import httpx
import respx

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


@respx.mock
async def test_tool_calling_row():
    from app.config import LLMClient
    from app.contract import tool_calling_row

    llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")
    call = {"index": 0, "id": "a", "function": {"name": "avi_virtual_services", "arguments": "{}"}}
    body = b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": [call]}}]}).encode() + b"\n\ndata: [DONE]\n\n"
    route = respx.post("http://llm:8000/v1/chat/completions").mock(return_value=httpx.Response(200, content=body))
    row = await tool_calling_row(llm)
    assert row.status == "PASS" and row.note == "called: avi_virtual_services"
    route.mock(return_value=httpx.Response(400, json={"error": "tools unsupported"}))
    row = await tool_calling_row(llm)
    assert row.status == "FAIL" and "MAMBA_LLM_TOOLS=off" in row.note
