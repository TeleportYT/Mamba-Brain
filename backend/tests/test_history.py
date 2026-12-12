"""'Seen this before': real problems that cleared are remembered with their fix, and new alerts are matched
against them (same object, same kind elsewhere, similar words), in the panel, the API and The Watcher."""

from datetime import UTC, datetime, timedelta

import respx
from fastapi.testclient import TestClient
from sqlmodel import delete, select

from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine import history
from app.engine.critical_triage import Observation
from app.main import app
from app.models import Alert, AlertSource, PastIncident, Severity
from tests.test_agent import Script, ask, calls, sse, text

DN = "DC1:topology/pod-1/node-101/sys/phys-[eth1/49]/phys/fault-F0532"


async def _reset():
    async with session_scope() as s:
        await s.exec(delete(PastIncident))
        await s.commit()
        await history.seed_demo(s)


def test_signature_ignores_which_object():
    a = history.signature("aci", "[DC1] F0532 interface-physical-down", DN)
    b = history.signature("aci", "[DC2] F0532 interface-physical-down",
                          "DC2:topology/pod-2/node-1203/sys/phys-[eth1/7]/phys/fault-F0532")
    assert a == b == "aci:F0532:topology/pod-#/node-#/sys/phys-[#]/phys"
    assert history.signature("aci", "[DC1] F1394 config-error", "DC1:uni/tn-PROD/BD-BD_APP/fault-F1394") != a


async def test_same_object_ranks_first_with_every_recorded_fix():
    await _reset()
    async with session_scope() as s:
        m = await history.similar(s, "aci", "[DC1] F0532 interface-physical-down", DN, "aci:" + DN)
    assert m[0].score == 1.0 and m[0].times == 3 and m[0].why == "same problem on the same object"
    assert "CHG0004112" in m[0].fixes[0] and "Re-seated" in m[0].fixes[1]  # latest fix first
    assert m[1].score == 0.8 and "node-201" in m[1].incident.object_dn  # same kind, other leaf
    assert "Patch cable" in history.describe(m[1])


async def test_words_match_across_systems_and_new_problems_say_so():
    await _reset()
    async with session_scope() as s:
        m = await history.similar(s, "", "payments virtual service down again", "vs-payments")
        assert m and "vs-payments" in m[0].incident.title and "full disk" in m[0].fixes[0]
        assert await history.similar(s, "", "NTP drift on spine-1001", "spine-1001") == []


async def test_a_verified_alert_that_clears_is_remembered_and_enriched():
    async with session_scope() as s:
        await s.exec(delete(PastIncident))
        await s.exec(delete(Alert).where(Alert.source == AlertSource.grafana))
        await s.commit()
        ob = Observation(fingerprint="grafana:hist1", source=AlertSource.grafana, severity=Severity.critical,
                         title="Spine down", detail="", object_dn="spine-201",
                         started=datetime.now(UTC) - timedelta(minutes=20))
        await triage.ingest(s, AlertSource.grafana, [ob])  # aged: verified on the first poll
        await triage.ingest(s, AlertSource.grafana, [])     # gone: resolved -> remembered
        rows = (await s.exec(select(PastIncident))).all()
        assert len(rows) == 1 and rows[0].fingerprint == "grafana:hist1" and rows[0].duration_s >= 19 * 60
        assert await history.enrich(s, None) == 1 and rows[0].enriched
        # a pending alert that disappears (a blip) is not an incident
        await triage.ingest(s, AlertSource.grafana, [Observation(
            fingerprint="grafana:blip", source=AlertSource.grafana, severity=Severity.major, title="blip",
            detail="", object_dn="x", started=datetime.now(UTC))])
        await triage.ingest(s, AlertSource.grafana, [])
        assert len((await s.exec(select(PastIncident))).all()) == 1


async def test_enrich_attaches_apic_changes_before_it_cleared():
    class Apic:
        async def audit_log(self, since, limit=300):
            at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
            return [{"created": at, "user": "admin.dana", "ind": "modification",
                     "affected": "uni/infra/hpaths-101_eth1_49", "descr": "port re-enabled"}]

    async with session_scope() as s:
        await s.exec(delete(PastIncident))
        s.add(PastIncident(fingerprint="aci:x", source="aci", title="F0532", object_dn="DC1:topology/x",
                           resolved_at=datetime.now(UTC)))
        await s.commit()
        await history.enrich(s, Apic())
        r = (await s.exec(select(PastIncident))).first()
    assert r.changes_near[0]["user"] == "admin.dana"
    assert "APIC change before it cleared: admin.dana modification" in history.describe(
        history.Match(1.0, "same", r, 1, []))


def _login(c):
    tok = c.post("/api/auth/login", json={"username": "engineer", "password": "mamba"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_panel_api_shows_seen_before_and_the_team_can_write_the_fix():
    await _reset()
    async with session_scope() as s:
        await s.exec(delete(Alert).where(Alert.fingerprint == "aci:" + DN))
        s.add(Alert(fingerprint="aci:" + DN, source=AlertSource.aci, severity=Severity.critical, state="verified",
                    title="[DC1] F0532 interface-physical-down", object_dn=DN))
        await s.commit()
    with TestClient(app) as c:
        h = _login(c)
        a = next(x for x in c.get("/api/alerts", headers=h).json()["alerts"] if x["fingerprint"] == "aci:" + DN)
        sb = a["seen_before"][0]
        assert sb["times"] == 3 and sb["why"] == "same problem on the same object" and sb["fixes"]
        found = c.get("/api/history", headers=h, params={"q": "vs-payments down"}).json()["incidents"]
        assert found and "full disk" in found[0]["resolution"]
        latest = c.get("/api/history", headers=h).json()["incidents"]
        open_one = next(x for x in latest if not x["resolution"])
        r = c.post(f"/api/history/{open_one['incident_id']}/resolution", headers=h,
                   json={"text": "Cleaned the optic with a fibre cleaner; no errors since."})
        assert r.status_code == 200 and r.json()["resolved_by"] == "engineer"
        url = f"/api/history/{open_one['incident_id']}/resolution"
        assert c.post(url, headers=h, json={"text": "x"}).status_code == 422
    async with session_scope() as s:
        await s.exec(delete(Alert).where(Alert.fingerprint == "aci:" + DN))
        await s.commit()


@respx.mock
async def test_the_watcher_asks_its_incident_memory():
    await _reset()
    script = Script(sse(calls(("seen_before", {"symptom": "leaf-101 eth1/49 port down F0532"}))),
                    sse(text("Yes, three times; last time the QSFP was replaced [L1].")))
    r, events = await ask(script, "Has leaf-101 eth1/49 gone down before? How did we fix it?")
    assert "seen_before" in {t["function"]["name"] for t in script.bodies[0]["tools"]}
    tool = next(m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "CHG0004112" in tool and "3 time(s)" in tool
