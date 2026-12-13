"""Scheduled jobs really run: the scheduler fires them on their triggers, results land in the Jobs panel,
Run now reaches the worker through Redis, and Run now still runs when no worker is alive."""

import asyncio
import fnmatch
import json

from fastapi.testclient import TestClient

from app import worker
from app.config import get_settings
from app.db import session_scope
from app.events import get_bus
from app.jobs import run_job
from app.main import app
from app.models import WatcherJob


class FakeRedis:
    """The few Redis calls the bus, the worker and the API use, in memory."""

    def __init__(self):
        self.kv, self.lists = {}, {}

    async def set(self, k, v, ex=None):
        self.kv[k] = v

    async def get(self, k):
        return self.kv.get(k)

    async def scan_iter(self, pattern):
        for k in list(self.kv):
            if fnmatch.fnmatch(k, pattern):
                yield k

    async def publish(self, *a):
        return 0

    async def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)

    async def blpop(self, k, timeout=0):
        for _ in range(int(timeout * 20) or 1):
            if self.lists.get(k):
                return k, self.lists[k].pop(0)
            await asyncio.sleep(0.05)
        return None


async def _row(job_id):
    async with session_scope() as s:
        return await s.get(WatcherJob, job_id)


async def test_scheduler_fires_jobs_on_their_trigger(monkeypatch):
    monkeypatch.setattr(get_settings(), "critical_poll_seconds", 1)
    before = await _row("aci_critical")
    sched, labels = worker.build_scheduler()
    assert labels["aci_critical"] == "every 1 s"
    sched.start()
    try:
        for _ in range(100):  # the first run fires after 1 s; earlier tests may leave thousands of alerts to clear
            await asyncio.sleep(0.1)
            row = await _row("aci_critical")
            if row and row.last_run and (before is None or before.last_run is None or row.last_run > before.last_run):
                break
        await worker._sync_rows(sched, labels)
    finally:
        sched.shutdown(wait=False)
    row = await _row("aci_critical")
    assert row.last_run is not None and row.last_status.startswith("ok:"), row
    assert before is None or before.last_run is None or row.last_run > before.last_run
    assert row.trigger == "every 1 s" and row.next_run is not None
    assert (await _row("environment_digest")).trigger == "off: set MAMBA_DIGEST_TIMES"


async def test_a_disabled_job_skips_its_schedule_but_run_now_forces_it():
    async with session_scope() as s:
        row = await s.get(WatcherJob, "avi_critical") or WatcherJob(id="avi_critical")
        row.enabled, row.last_status = False, "before"
        s.add(row)
        await s.commit()
    await run_job("avi_critical")
    assert (await _row("avi_critical")).last_status == "before"
    await run_job("avi_critical", force=True)
    assert (await _row("avi_critical")).last_status.startswith("ok:")
    async with session_scope() as s:
        row = await s.get(WatcherJob, "avi_critical")
        row.enabled = True
        s.add(row)
        await s.commit()


async def test_heartbeat_never_raises_and_publishes_liveness(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(get_bus(), "_r", lambda: asyncio.sleep(0, fake))
    sched, labels = worker.build_scheduler()
    worker.LABELS.update(labels)
    sched.start()
    try:
        await worker.heartbeat(sched)
    finally:
        sched.shutdown(wait=False)
    beat = json.loads(fake.kv["mamba:state:worker"])
    assert beat["running"] is True and beat["jobs"] >= 6

    async def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(worker, "_sync_rows", boom)
    await worker.heartbeat(sched)  # logged, not raised: the scheduler keeps going


def _admin(c):
    r = c.post("/api/auth/login", json={"username": "admin", "password": "mamba"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def test_run_now_goes_through_redis_to_the_worker(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(get_bus(), "_r", lambda: asyncio.sleep(0, fake))
    await get_bus().set_state("worker", {"at": "now", "jobs": 7}, ttl_s=90)
    with TestClient(app) as c:
        h = _admin(c)
        assert c.get("/api/watchers/status", headers=h).json()["worker"] == "up"
        r = c.post("/api/watchers/smb_index/run", headers=h).json()
    assert r["runs_in"] == "worker"
    assert json.loads(fake.lists["mamba:commands"][0]) == {"run": "smb_index", "by": "admin"}
    loop = asyncio.create_task(worker._command_loop())
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            row = await _row("smb_index")
            if row and row.last_status.startswith("ok:") and not fake.lists["mamba:commands"]:
                break
        await asyncio.gather(*worker._tasks)
    finally:
        loop.cancel()
    row = await _row("smb_index")
    assert row.last_status.startswith("ok:") and row.last_run is not None


def test_run_now_runs_in_the_api_when_no_worker_is_alive(monkeypatch):
    fake = FakeRedis()  # Redis up, but no heartbeat: the worker container is down
    monkeypatch.setattr(get_bus(), "_r", lambda: asyncio.sleep(0, fake))
    with TestClient(app) as c:
        h = _admin(c)
        st = c.get("/api/watchers/status", headers=h).json()
        assert st["worker"] == "down" and "NOT running" in st["detail"]
        r = c.post("/api/watchers/nightly_audit/run", headers=h).json()
        assert r["runs_in"] == "api" and not fake.lists.get("mamba:commands")
        rows = {j["id"]: j for j in c.get("/api/watchers", headers=h).json()}
    assert rows["nightly_audit"]["last_status"].startswith("ok:")


async def test_command_loop_survives_redis_timeouts_and_errors(monkeypatch):
    """redis-py raises TimeoutError when a BLPOP idles past the socket timeout: that used to end the loop
    silently after the first quiet seconds, so Run now never reached the worker again."""
    fake = FakeRedis()
    calls = {"n": 0}
    real = fake.blpop

    async def flaky(k, timeout=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("idle")
        if calls["n"] == 2:
            raise ConnectionError("redis restarting")
        return await real(k, timeout)

    fake.blpop = flaky
    nap = asyncio.sleep
    monkeypatch.setattr(worker.asyncio, "sleep", lambda *_: nap(0))
    async def _r():
        return fake

    monkeypatch.setattr(get_bus(), "_r", _r)
    ran = []

    async def fake_run(job_id, force=False, **_):
        ran.append(job_id)

    monkeypatch.setattr(worker, "run_job", fake_run)
    await fake.rpush("mamba:commands", json.dumps({"run": "smb_index"}))
    loop = asyncio.create_task(worker._command_loop())
    try:
        for _ in range(200):
            await nap(0)
            if ran:
                break
    finally:
        loop.cancel()
    assert ran == ["smb_index"] and calls["n"] >= 3
