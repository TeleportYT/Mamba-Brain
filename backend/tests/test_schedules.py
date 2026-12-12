"""Team-managed schedules: admins manage them from the UI at runtime; the worker applies changes without a
restart; checks really run The Watcher and keep their results; overrides of built-in jobs come and go."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import worker
from app.config import get_settings
from app.db import session_scope
from app.engine import schedules as eng
from app.main import app
from app.models import Schedule, ScheduleRun


def _login(c, user):
    tok = c.post("/api/auth/login", json={"username": user, "password": "mamba"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c, _login(c, "engineer"), _login(c, "admin")
        for s in c.get("/api/schedules", headers=_login(c, "admin")).json()["schedules"]:
            c.delete(f"/api/schedules/{s['id']}", headers=_login(c, "admin"))


def test_admins_manage_schedules_and_everyone_sees_them(client):
    c, h, adm = client
    body = {"name": "BGP on border leaves", "prompt": "Are all BGP sessions on the border leaves up?",
            "cron": "0 7 * * 0-4"}
    assert c.post("/api/schedules", headers=h, json=body).status_code == 403
    r = c.post("/api/schedules", headers=adm, json=body)
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert r.json()["schedule"] == "cron '0 7 * * 0-4' Asia/Jerusalem" and r.json()["next_run"]
    listed = c.get("/api/schedules", headers=h).json()
    assert [s["name"] for s in listed["schedules"]] == ["BGP on border leaves"]
    assert "nightly_audit" in {j["id"] for j in listed["jobs"]}
    r = c.patch(f"/api/schedules/{sid}", headers=adm, json={"every_minutes": 30, "cron": "", "enabled": False})
    assert r.status_code == 200 and r.json()["schedule"] == "every 30 min" and r.json()["enabled"] is False
    assert r.json()["next_run"] is None
    assert c.delete(f"/api/schedules/{sid}", headers=h).status_code == 403
    assert c.delete(f"/api/schedules/{sid}", headers=adm).json() == {"deleted": sid}
    log = c.get("/api/audit-log", headers=adm).json()
    assert {"schedule.create", "schedule.update", "schedule.delete"} <= {x["action"] for x in log}


@pytest.mark.parametrize("body,err", [
    ({"name": "x", "prompt": "Anything wrong?", "every_minutes": 5}, "at most every 15 min"),
    ({"name": "x", "prompt": "Anything wrong?", "cron": "*/5 * * * *"}, "at most every 15 min"),
    ({"name": "x", "prompt": "Anything wrong?", "cron": "not a cron"}, "bad cron"),
    ({"name": "x", "prompt": "hi", "every_minutes": 60}, "5 to 2000"),
    ({"name": "x", "kind": "job", "job_id": "rm_rf", "every_minutes": 60}, "unknown job"),
    ({"name": "x", "prompt": "Anything wrong?", "every_minutes": 60, "notify": "always"}, "notify_to"),
    ({"name": "x", "prompt": "Anything wrong?", "every_minutes": 60, "notify": "always", "notify_to": "nope"},
     "email addresses"),
    ({"name": "", "prompt": "Anything wrong?", "every_minutes": 60}, "name"),
])
def test_unsafe_or_broken_schedules_are_refused(client, body, err):
    c, _, adm = client
    r = c.post("/api/schedules", headers=adm, json=body)
    assert r.status_code == 422 and err in r.json()["detail"], r.text
    assert c.post("/api/schedules/preview", headers=adm, json=body).status_code == 422


def test_preview_shows_next_runs(client):
    c, h, _ = client
    r = c.post("/api/schedules/preview", headers=h, json={"name": "x", "prompt": "Anything wrong?",
                                                          "cron": "30 8 * * *"})
    runs = [datetime.fromisoformat(x) for x in r.json()["next_runs"]]
    assert len(runs) == 3 and all((b - a) == timedelta(days=1) for a, b in zip(runs, runs[1:], strict=False))
    assert runs[0].hour == 8 and runs[0].minute == 30


def test_attention_line():
    assert eng.needs_attention("STATUS: ATTENTION\nleaf-102 is down [L1]")
    assert eng.needs_attention("**Status:** Attention - two pools degraded")
    assert not eng.needs_attention("STATUS: OK\nall good [L1]")


async def _add(**kw) -> int:
    async with session_scope() as s:
        row = Schedule(**{"name": "t", "prompt": "Is anything critical open right now?", "every_minutes": 60, **kw})
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return row.id


async def _get(sid):
    async with session_scope() as s:
        return await s.get(Schedule, sid)


async def test_worker_applies_changes_without_restart():
    sched, labels = worker.build_scheduler()
    worker.LABELS.clear()
    worker.LABELS.update(labels)
    sched.start(paused=True)
    try:
        sid = await _add(name="crit", every_minutes=60)
        jid = await _add(name="faster audit", kind="job", job_id="nightly_audit", prompt="", cron="0 */6 * * *")
        await worker.sync_schedules(sched)
        assert sched.get_job(f"sched:{sid}") is not None
        assert str(sched.get_job("nightly_audit").trigger).startswith("cron[month='*', day='*', day_of_week='*', "
                                                                       "hour='*/6'")
        assert worker.LABELS["nightly_audit"].startswith("team: cron '0 */6 * * *'")
        assert await worker.sync_schedules(sched) == {"added": 0, "changed": 0, "removed": 0}  # idempotent

        async with session_scope() as s:  # edit the check, pause the override
            row = await s.get(Schedule, sid)
            row.every_minutes, row.updated_at = 120, datetime.now(UTC)
            ov = await s.get(Schedule, jid)
            ov.enabled, ov.updated_at = False, datetime.now(UTC)
            s.add(row)
            s.add(ov)
            await s.commit()
        await worker.sync_schedules(sched)
        assert sched.get_job(f"sched:{sid}").trigger.interval == timedelta(minutes=120)
        assert worker.LABELS["nightly_audit"] == labels["nightly_audit"]  # default back

        async with session_scope() as s:
            await s.delete(await s.get(Schedule, sid))
            await s.delete(await s.get(Schedule, jid))
            await s.commit()
        await worker.sync_schedules(sched)
        assert sched.get_job(f"sched:{sid}") is None
    finally:
        sched.shutdown(wait=False)


async def test_a_check_runs_the_watcher_and_keeps_its_results(monkeypatch):
    monkeypatch.setattr(get_settings(), "schedule_keep_runs", 2)
    sid = await _add(name="crit check")
    for _ in range(3):
        status = await eng.run_check(sid, force=True)
    row = await _get(sid)
    assert status in ("ok", "attention") and row.last_status == status and row.last_run and row.last_result
    async with session_scope() as s:
        from sqlmodel import select

        runs = (await s.exec(select(ScheduleRun).where(ScheduleRun.schedule_id == sid))).all()
    assert len(runs) == 2  # pruned to schedule_keep_runs


async def test_a_paused_check_does_not_run_unless_forced():
    sid = await _add(name="paused", enabled=False)
    assert await eng.run_check(sid) == "skipped"
    assert (await _get(sid)).last_run is None


async def test_email_on_attention_only(monkeypatch):
    sent = []

    async def fake_send(name, status, body, to):
        sent.append((name, status, to))

    monkeypatch.setattr(eng, "send_result", fake_send)
    monkeypatch.setattr(eng, "needs_attention", lambda a: False)
    sid = await _add(name="quiet", notify="attention", notify_to="l3@corp.local")
    await eng.run_check(sid, force=True)
    assert sent == []
    monkeypatch.setattr(eng, "needs_attention", lambda a: True)
    await eng.run_check(sid, force=True)
    assert sent == [("quiet", "attention", ["l3@corp.local"])]


def test_run_now_without_a_worker_runs_in_the_api(client):
    c, _, adm = client
    sid = c.post("/api/schedules", headers=adm, json={"name": "now", "prompt": "Anything critical open?",
                                                      "every_minutes": 60}).json()["id"]
    r = c.post(f"/api/schedules/{sid}/run", headers=adm).json()
    assert r["runs_in"] == "api"
    row = next(s for s in c.get("/api/schedules", headers=adm).json()["schedules"] if s["id"] == sid)
    assert row["last_status"] in ("ok", "attention") and row["last_result"]
    assert len(c.get(f"/api/schedules/{sid}/runs", headers=adm).json()) == 1


def test_every_check_is_read_only_by_construction():
    """Scheduled checks go through the same Reasoner and GET-only tools as chat: no new write path."""
    import inspect

    src = inspect.getsource(eng)
    assert "Reasoner" in src
    for verb in (".post(", ".put(", ".patch(", ".delete(\"", "httpx."):
        assert verb not in src.replace("session.delete", ""), verb


