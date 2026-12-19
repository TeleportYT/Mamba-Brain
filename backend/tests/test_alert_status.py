"""H4: the Critical panel says which sources were read. N2: acknowledge alerts and maintenance windows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.db import session_scope
from app.engine import alert_status
from app.main import app
from app.models import Alert, AlertSource, AlertState, Severity


def _login(c, user="engineer"):
    t = c.post("/api/auth/login", json={"username": user, "password": "mamba"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


async def test_record_reads_ok_failing_off_and_removed_sites():
    await alert_status.record_reads("aci", ["DC1", "DC2"], {"DC2": "ConnectTimeout: no answer"})
    await alert_status.record_reads("grafana", [], {}, off="Grafana not configured (MAMBA_GRAFANA_URL is empty)")
    async with session_scope() as s:
        rows = {r["key"]: r for r in await alert_status.sources(s)}
    assert rows["aci:DC1"]["state"] == "ok" and rows["aci:DC1"]["last_ok_at"]
    dc2 = rows["aci:DC2"]
    assert dc2["state"] == "failing" and dc2["failing_since"] and "no answer" in dc2["error"]
    assert dc2["label"] == "ACI DC2" and rows["grafana:"]["state"] == "off"
    first_fail = dc2["failing_since"]
    await alert_status.record_reads("aci", ["DC1", "DC2"], {"DC2": "still down"})
    async with session_scope() as s:
        rows = {r["key"]: r for r in await alert_status.sources(s)}
    assert rows["aci:DC2"]["failing_since"] == first_fail  # "failing since" keeps the first failure
    await alert_status.record_reads("aci", ["DC1"], {})  # DC2 removed from the Sites page: no longer shown
    async with session_scope() as s:
        keys = {r["key"] for r in await alert_status.sources(s)}
    assert "aci:DC2" not in keys and "aci:DC1" in keys


async def test_pollers_record_what_they_read():
    from app.jobs import aci_critical, avi_critical

    await aci_critical()
    await avi_critical()
    async with session_scope() as s:
        rows = await alert_status.sources(s)
    assert any(r["kind"] == "aci" and r["state"] == "ok" for r in rows)
    assert any(r["kind"] == "avi" and r["state"] == "ok" for r in rows)


async def _alert(fp: str, site: str = "DC1", dn: str = "topology/pod-1/node-101/sys/ch") -> int:
    async with session_scope() as s:
        a = Alert(fingerprint=fp, source=AlertSource.aci, severity=Severity.critical, state=AlertState.verified,
                  title=f"fault {fp}", object_dn=dn, raw={"site": site})
        s.add(a)
        await s.commit()
        await s.refresh(a)
        return a.id


async def _drop(*ids):
    async with session_scope() as s:
        for i in ids:
            if a := await s.get(Alert, i):
                await s.delete(a)
        await s.commit()


async def test_acknowledge_and_maintenance_through_the_api():
    a1 = await _alert("n2-ack")
    a2 = await _alert("n2-mw", site="DC2", dn="topology/pod-1/node-201/sys/psu")
    try:
        with TestClient(app) as c:
            eng, viewer = _login(c), _login(c, "viewer")
            r = c.post(f"/api/alerts/{a1}/ack", headers=eng, json={"owner": "Dana", "note": "on it", "minutes": 60})
            assert r.status_code == 200 and r.json()["owner"] == "Dana"
            past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
            assert c.post(f"/api/alerts/{a1}/ack", headers=eng, json={"until": past}).status_code == 422
            bad = c.post("/api/maintenance", headers=eng, json={"reason": "x", "site": "DC2", "minutes": 30})
            assert bad.status_code == 422
            noscope = {"reason": "no scope", "minutes": 30}
            assert c.post("/api/maintenance", headers=eng, json=noscope).status_code == 422
            w = c.post("/api/maintenance", headers=eng,
                       json={"reason": "PSU swap on node-201", "site": "DC2", "match": "node-201", "minutes": 90})
            assert w.status_code == 200 and w.json()["state"] == "active"
            body = c.get("/api/alerts", headers=eng).json()
            by_id = {a["id"]: a for a in body["alerts"]}
            assert by_id[a1]["ack"]["owner"] == "Dana" and by_id[a1]["ack"]["until"]
            assert by_id[a2]["maintenance"]["reason"] == "PSU swap on node-201"
            assert body["quiet"] >= 2 and any(m["id"] == w.json()["id"] for m in body["maintenance"])
            assert "sources" in body
            # viewers see it but can't change it
            assert c.post(f"/api/alerts/{a2}/ack", headers=viewer, json={}).status_code == 403
            assert c.delete(f"/api/maintenance/{w.json()['id']}", headers=viewer).status_code == 403
            assert c.delete(f"/api/maintenance/{w.json()['id']}", headers=eng).json()["ok"] is True
            assert c.delete(f"/api/alerts/{a1}/ack", headers=eng).json()["ok"] is True
            by_id = {a["id"]: a for a in c.get("/api/alerts", headers=eng).json()["alerts"]}
            assert "ack" not in by_id[a1] and "maintenance" not in by_id[a2]
    finally:
        await _drop(a1, a2)


async def test_ack_ends_when_alert_clears_and_expired_ack_is_ignored():
    a1 = await _alert("n2-clear")
    try:
        async with session_scope() as s:
            a = await s.get(Alert, a1)
            await alert_status.acknowledge(s, a, "engineer", until=datetime.now(UTC) - timedelta(seconds=1))
            assert await alert_status.quiet_info(s, [a]) == {}  # expired
            await alert_status.acknowledge(s, a, "engineer")
            assert (await alert_status.quiet_info(s, [a]))[a1]["ack"]["owner"] == "engineer"
            assert await alert_status.clear_acks(s, [a.fingerprint]) == 1
            assert await alert_status.quiet_info(s, [a]) == {}
    finally:
        await _drop(a1)


def test_window_matching():
    from app.models import MaintenanceWindow

    a = Alert(fingerprint="x", source=AlertSource.avi, severity=Severity.major, title="vs-payments down",
              object_dn="vs-payments", raw={"site": "AVI-DC1"})
    assert alert_status.window_matches(MaintenanceWindow(source="avi"), a)
    assert alert_status.window_matches(MaintenanceWindow(site="avi-dc1", match="payments"), a)
    assert not alert_status.window_matches(MaintenanceWindow(site="AVI-DC2"), a)
    assert not alert_status.window_matches(MaintenanceWindow(source="aci"), a)
    assert not alert_status.window_matches(MaintenanceWindow(), a)  # no scope never matches everything


def test_suggestions_count_per_category_and_filter():
    with TestClient(app) as c:
        h = _login(c)
        body = c.get("/api/suggestions", headers=h).json()
        assert sum(body["by_category"].values()) == body["total"]
        if body["by_category"]:
            cat = next(iter(body["by_category"]))
            one = c.get("/api/suggestions", headers=h, params={"category": cat, "limit": 1000}).json()
            assert {s["category"] for s in one["suggestions"]} == {cat}
            assert len(one["suggestions"]) == body["by_category"][cat]
