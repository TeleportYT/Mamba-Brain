"""Change review: a planned change is checked against live state (read-only) before the window: what it
touches, what depends on it right now, and what the plan is missing."""

import asyncio
from datetime import UTC, datetime

import respx
from fastapi.testclient import TestClient

from app.config import get_settings
from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.db import session_scope
from app.engine import change_review as cr
from app.main import app
from tests.test_agent import Script, ask, calls, sse, text


async def _review(change: str, planned: datetime | None = None) -> cr.Impact:
    apic, avi = ApicFabric.from_settings(), AviClient.from_settings()
    try:
        async with session_scope() as s:
            return await cr.analyze(s, change, planned, apic, avi)
    finally:
        await apic.aclose()
        await avi.aclose()


def _lines(imp: cr.Impact, level: str) -> list[str]:
    return [f.what for f in imp.findings if f.level == level]


async def test_shutting_the_only_healthy_border_leaf_is_high():
    imp = await _review("Shutdown border-leaf-201 eth1/48 to replace the optic. Rollback: no shut.")
    assert imp.risk == "high" and imp.destructive and imp.has_rollback
    assert imp.targets["nodes"] == ["border-leaf-201 (node-201, DC1)"] and imp.targets["interfaces"] == ["eth1/48"]
    high = _lines(imp, "high")
    assert any("L3Out PROD/L3O_FW_EDGE" in h and "node-202 peer 10.255.10.6 idle" in h for h in high)


async def test_the_other_border_leaf_fails_over_and_says_so():
    imp = await _review("Reload border-leaf-202 for the NX-OS upgrade, rollback: boot the previous image.")
    assert not any("L3Out" in h for h in _lines(imp, "high"))
    assert any("traffic should move to node-201" in x for x in _lines(imp, "low"))


async def test_hosts_whose_other_uplink_is_on_a_dead_leaf_lose_their_vms():
    # esxi-01/02 are dual-homed to leaf-101 and leaf-102, but leaf-102 is inactive in the fixtures
    imp = await _review("Upgrade leaf-101 tonight. Rollback: downgrade.")
    high = _lines(imp, "high")
    assert any("esxi-01.corp.local" in h and "not active" in h and "web01" in h for h in high)


async def test_epg_in_use_and_missing_rollback():
    imp = await _review("Delete EPG_APP from AP_SHOP, it was migrated.")
    assert imp.risk == "high" and not imp.has_rollback
    assert any("EPG EPG_APP is in use" in h and "C_WEB_TO_APP" in h for h in _lines(imp, "high"))
    assert any("no rollback" in m for m in _lines(imp, "medium"))


async def test_unknown_objects_and_change_windows(monkeypatch):
    monkeypatch.setattr(get_settings(), "change_windows", "Mon 22:00-02:00")
    planned = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)  # Tuesday 12:00 in Israel
    imp = await _review("Swap the cables in rack 7. Rollback: swap back.", planned)
    assert imp.in_window is False and imp.risk == "medium"
    med = _lines(imp, "medium")
    assert any("names nothing" in m for m in med) and any("outside the change windows" in m for m in med)
    ok = await _review("Swap the cables on leaf-103. Rollback: swap back.", datetime(2026, 12, 14, 21, 0, tzinfo=UTC))
    assert ok.in_window is True


async def test_pool_member_with_no_slack_and_unknown_addresses():
    imp = await _review("Remove 10.10.40.7 and 10.99.99.99 from service for patching; rollback re-enable them.")
    assert imp.targets["ips"] == ["10.10.40.7", "10.99.99.99"] and imp.risk == "high"
    assert any("pool pool-intranet" in h and "1/2 members up" in h for h in _lines(imp, "high"))
    assert any("10.99.99.99 is not seen" in x for x in _lines(imp, "low"))
    vm = await _review("Patch 10.10.20.15 (web01). Rollback: snapshot.")
    assert any("10.10.20.15 is learned in the fabric" in x and "web01" in x for x in _lines(vm, "info"))


def _login(c):
    tok = c.post("/api/auth/login", json={"username": "engineer", "password": "mamba"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_api_runs_the_review_in_the_background():
    with TestClient(app) as c:
        h = _login(c)
        assert c.post("/api/change-reviews", headers=h, json={"text": "x"}).status_code == 422
        r = c.post("/api/change-reviews", headers=h, json={
            "text": "Shutdown border-leaf-201 eth1/48 to replace the optic.\nRollback: no shut.",
            "ticket": "CHG0009001", "planned_at": "2026-12-14T23:00:00"})
        assert r.status_code == 200
        rid = r.json()["id"]
        row = {}
        for _ in range(50):
            row = c.get(f"/api/change-reviews/{rid}", headers=h).json()
            if row["status"] in ("done", "error"):
                break
            asyncio.run(asyncio.sleep(0.1))
        assert row["status"] == "done" and row["risk"] == "high" and row["review"]
        assert row["title"].startswith("Shutdown border-leaf-201") and row["planned_at"].startswith("2026-12-14T21:00")
        listed = c.get("/api/change-reviews", headers=h).json()["reviews"]
        assert listed[0]["id"] == rid and "text" not in listed[0] and listed[0]["findings"] >= 1
        assert c.get("/api/change-reviews/99999", headers=h).status_code == 404


@respx.mock
async def test_the_watcher_reviews_a_change_on_request():
    script = Script(sse(calls(("review_change", {"change": "shut border-leaf-201 eth1/48"}))),
                    sse(text("RISK: HIGH. border-leaf-202's BGP is idle, so this cuts the firewall path [L1].")))
    r, events = await ask(script, "Tonight I want to shut border-leaf-201 eth1/48. Anything I should know?")
    assert "review_change" in {t["function"]["name"] for t in script.bodies[0]["tools"]}
    tool = next(m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "Deterministic risk: HIGH" in tool and "10.255.10.6 idle" in tool
