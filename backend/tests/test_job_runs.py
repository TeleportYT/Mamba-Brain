"""Every job run is kept with what triggered it, how long it took, the steps it performed and what it found,
in plain words, so the Jobs panel can show more than 'run 2: ok, 34 findings'."""

from fastapi.testclient import TestClient
from sqlmodel import select

from app.config import get_settings
from app.db import session_scope
from app.jobs import mark_interrupted, run_job
from app.main import app
from app.models import JobRun


async def _last(job_id: str) -> JobRun:
    async with session_scope() as s:
        return (await s.exec(select(JobRun).where(JobRun.job_id == job_id).order_by(JobRun.id.desc()))).first()


def _login(c, user="engineer"):
    tok = c.post("/api/auth/login", json={"username": user, "password": "mamba"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_nightly_audit_run_lists_checks_and_findings_with_links():
    await run_job("nightly_audit", force=True, trigger="run_now", by="admin.vivien")
    jr = await _last("nightly_audit")
    assert jr.status == "ok" and jr.trigger == "run_now" and jr.triggered_by == "admin.vivien"
    assert jr.finished_at is not None and jr.duration_ms >= 0
    names = [st["name"] for st in jr.steps]
    assert names[0].startswith("Take a read-only snapshot") and any("Certificates" in n for n in names)
    assert any("Contracts" in n for n in names) and all(st["ok"] for st in jr.steps)
    assert jr.finding_count == len(jr.findings) > 0
    assert jr.summary.startswith("Audit run ") and f"{jr.finding_count} finding" in jr.summary
    assert "{" not in jr.summary  # plain words, not a dict
    f = jr.findings[0]
    assert {"severity", "title", "object", "site", "evidence", "change", "link"} <= set(f)
    assert f["link"]["kind"] == "suggestion" and f["link"]["id"]
    # the steps' counts add up to the findings
    assert sum(st["count"] or 0 for st in jr.steps[1:]) == jr.finding_count


async def test_poller_summary_is_plain_and_explains_suppressed():
    await run_job("aci_critical", force=True, trigger="schedule")
    first = await _last("aci_critical")
    await run_job("aci_critical", force=True, trigger="schedule")
    jr = await _last("aci_critical")
    assert jr.id != first.id and jr.status == "ok"
    assert "active ACI fault" in jr.summary or "No active ACI fault" in jr.summary
    assert "{" not in jr.summary and "'new'" not in jr.summary
    assert jr.steps[0]["name"].startswith("Read critical and major faults") and jr.steps[0]["count"] is not None
    assert jr.stats.keys() >= {"new", "verified", "suppressed", "resolved"}
    for f in jr.findings:
        assert f["change"] and f["severity"] and f["title"]
        if f["change"] != "cleared":
            assert f["link"]["kind"] == "alert"
    if jr.findings:  # nothing new on the second poll: everything is "still ..."
        assert any(f["change"].startswith("still") or f["change"].startswith("now") for f in jr.findings)


async def test_errors_are_recorded_and_runs_are_pruned(monkeypatch):
    from app import jobs

    async def boom() -> str:
        raise RuntimeError("APIC said no")

    monkeypatch.setitem(jobs.JOBS, "grafana_critical", (boom, "Grafana"))
    monkeypatch.setattr(get_settings(), "job_keep_runs", 2)
    for _ in range(3):
        await run_job("grafana_critical", force=True)
    async with session_scope() as s:
        rows = (await s.exec(select(JobRun).where(JobRun.job_id == "grafana_critical"))).all()
    assert len(rows) == 2 and all(r.status == "error" and "APIC said no" in r.error for r in rows)


async def test_interrupted_runs_are_closed():
    async with session_scope() as s:
        s.add(JobRun(job_id="smb_index", status="running"))
        await s.commit()
    assert await mark_interrupted() >= 1
    jr = await _last("smb_index")
    assert jr.status == "error" and "interrupted" in jr.error


def test_api_lists_runs_and_shows_one_with_current_link_state():
    with TestClient(app) as c:
        h = _login(c)
        assert c.post("/api/watchers/nightly_audit/run", headers=_login(c, "admin.vivien")).status_code == 200
        runs = c.get("/api/job-runs?job=nightly_audit", headers=h).json()["runs"]
        assert runs and runs[0]["trigger_label"] and "findings" not in runs[0] and runs[0]["by_severity"]
        one = c.get(f"/api/job-runs/{runs[0]['id']}", headers=h).json()
        assert one["steps"] and one["findings"] and one["findings"][0]["link"]["now"] in ("open", "assigned",
                                                                                          "investigating", "dismissed",
                                                                                          "resolved")
        assert c.get("/api/job-runs/999999", headers=h).status_code == 404
    with TestClient(app) as anon:  # no session cookie
        assert anon.get("/api/job-runs?job=nightly_audit").status_code == 401
