"""The system check covers every part and its report never names anything real."""

import re

from sqlmodel import delete, select

from app import syscheck
from app.auth import ad_ldap, directory
from app.auth.ad_ldap import AuthError, Principal
from app.db import session_scope
from app.models import Document, KnowledgeSource, TopoItem, WatcherJob

PARTS = ["health", "self-check", "contract", "jobs", "access", "networks", "knowledge"]


async def test_report_covers_every_part_and_names_nothing():
    lines = await syscheck.run()
    text = syscheck.render(lines, [])
    assert list(dict.fromkeys(x.part for x in lines)) == PARTS
    assert not [x for x in lines if x.check == "this part could not run"], text
    assert "apic site-1: EPGs" in text and "apic site-2: EPGs" in text and "DEMO MODE" in text
    for real in ("DC1", "DC2", "EPG_WEB", "uni/", "tn-", "10.0.", "demo.local", "vs-shop", "Mamba-Admins", "\\\\"):
        assert real not in text, f"report leaked {real!r}"


def test_only_the_safe_part_of_an_error_is_kept():
    assert syscheck.reason("ConnectError: [Errno -2] apic-secret.corp.local not known") == "ConnectError"
    assert syscheck.reason("could not be read: HTTP 403 for https://apic-secret.corp.local") == "HTTP 403"
    assert syscheck.reason("login as CORP\\dana refused by dc1.corp.local") == ""


def test_same_site_same_number_and_integrations_are_numbered():
    alias = syscheck.Aliases()
    assert syscheck._system("apic:Haifa", alias) == "apic site-1"
    assert syscheck._system("avi:Eilat", alias) == "avi site-2"
    assert syscheck._system("apic:HAIFA", alias) == "apic site-1"
    assert syscheck._system("x_acme_cmdb", alias) == "integration-1"
    assert syscheck._system("grafana", alias) == "grafana"


def test_a_line_on_the_denylist_keeps_only_its_status():
    line = syscheck.Line("contract", "integration-1: orion", syscheck.FAIL, 3, 5, "HTTP 403")
    text = syscheck.render([line], [re.compile("orion", re.IGNORECASE)])
    assert "orion" not in text and "FAIL (hidden" in text and text.endswith("1 fail, 0 skipped)")


async def test_a_broken_part_does_not_hide_the_others(monkeypatch):
    async def boom(_alias):
        raise RuntimeError("apic-secret.corp.local")

    monkeypatch.setattr(syscheck, "contract_lines", boom)
    lines = await syscheck.run()
    bad = [x for x in lines if x.part == "contract"]
    assert [(x.status, x.note) for x in bad] == [(syscheck.FAIL, "RuntimeError")]
    assert list(dict.fromkeys(x.part for x in lines)) == PARTS


async def test_forgotten_folder_that_came_back_fails():
    base = "\\\\FS9.corp.local\\Share9\\"
    async with session_scope() as s:
        src = KnowledgeSource(name="Real share name", kind="smb", server="fs9.corp.local", share="share9",
                              exclude=["Old/2019"])
        s.add(src)
        s.add(Document(path=base + "Guides\\a.md", sha256="x", doc_type="md"))
        await s.commit()

    async def check():
        alias = syscheck.Aliases()
        mine = alias("source", "Real share name")
        return {x.check.partition(": ")[2]: x for x in await syscheck.forget_lines(alias) if x.check.startswith(mine)}

    try:
        got = await check()
        assert got["documents remembered"].count == 1
        assert got["still remembered after forgetting"].status == syscheck.PASS
        async with session_scope() as s:
            s.add(Document(path=base + "OLD\\2019\\Q1\\b.md", sha256="x", doc_type="md"))  # shares ignore case
            await s.commit()
        back = (await check())["still remembered after forgetting"]
        assert (back.status, back.count) == (syscheck.FAIL, 1)
    finally:
        async with session_scope() as s:
            await s.exec(delete(Document).where(Document.path.startswith(base)))
            await s.exec(delete(KnowledgeSource).where(KnowledgeSource.name == "Real share name"))
            await s.commit()


async def test_ad_sign_in_and_finder(monkeypatch):
    async def mode():
        return "password"

    async def search(q, kind, admin, password=""):
        assert (q, kind, password) == ("dana", "user", "pw")
        return {"results": [{"name": "Dana Real"}], "more": False}

    monkeypatch.setattr(directory, "mode", mode)
    monkeypatch.setattr(directory, "search", search)
    monkeypatch.setattr(ad_ldap, "_ldap_authenticate_sync", lambda u, p, r: Principal("dana", "Dana Real", "admin"))
    got = {x.check: x for x in await syscheck.access_lines("CORP\\dana", "pw")}
    assert got["AD sign-in"].status == syscheck.PASS and got["AD sign-in"].note == "level: admin"
    assert got["directory finder finds you"].count == 1
    monkeypatch.setattr(ad_ldap, "env_rules", lambda: [])  # nobody could sign in with AD: a real FAIL there
    assert (await syscheck.access_lines(None, ""))[0].status == syscheck.FAIL
    monkeypatch.undo()
    monkeypatch.setattr(ad_ldap, "env_rules", lambda: [])  # demo sign-in needs no groups
    assert (await syscheck.access_lines(None, ""))[0].status == syscheck.SKIP
    monkeypatch.setattr(directory, "mode", mode)

    def refuse(u, p, r):
        raise AuthError("dana is not in CN=Real Group,DC=corp")

    monkeypatch.setattr(ad_ldap, "_ldap_authenticate_sync", refuse)
    lines = await syscheck.access_lines("CORP\\dana", "bad")
    assert lines[-1].check == "AD sign-in" and lines[-1].status == syscheck.FAIL
    assert lines[-1].note == "AuthError"  # and no second bind


async def test_jobs_and_networks():
    async with session_scope() as s:
        job = await s.get(WatcherJob, "aci_critical") or WatcherJob(id="aci_critical")
        before = (job.enabled, job.last_run, job.last_status)
        from app.models import utcnow

        job.enabled, job.last_run, job.last_status = True, utcnow(), "error: HTTP 403 from apic-secret.corp.local"
        s.add(job)
        s.add(TopoItem(key="syscheck:vrf", kind="vrf", name="REAL-VRF", state="confirmed"))
        await s.commit()
    try:
        row = next(x for x in await syscheck.job_lines() if x.check == "aci_critical")
        assert (row.status, row.note) == (syscheck.FAIL, "HTTP 403")
        vrfs = next(x for x in await syscheck.network_lines() if x.check == "VRFs")
        assert vrfs.status == syscheck.PASS and vrfs.count >= 1 and "REAL" not in vrfs.note
    finally:
        async with session_scope() as s:
            job = await s.get(WatcherJob, "aci_critical")
            job.enabled, job.last_run, job.last_status = before
            s.add(job)
            await s.delete((await s.exec(select(TopoItem).where(TopoItem.key == "syscheck:vrf"))).one())
            await s.commit()
