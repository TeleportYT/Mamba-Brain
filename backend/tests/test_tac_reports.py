"""TAC reports: sanitized copies of reports for vendor support, reviewed on-prem before they leave."""
# ruff: noqa: E501  (report fixtures read better on one line)

from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import session_scope
from app.engine import sanitize as S
from app.models import Alert, AlertSource, AlertState, ChatTurn, Severity

REPORT = """# BD flood on uni/tn-ORION/ap-Payments/epg-web-prod in site DC1
APIC https://apic1.dc1.corp.local/api raises F0467 on leaf node-101 eth1/12 (APIC 6.0(7e)).
Endpoint 10.20.30.41/24 (MAC 00:50:56:AB:CD:EF) in BD bd_web_prod, VRF ORION-vrf.
Gateway 10.20.30.1, other subnet 10.20.31.5, mask 255.255.255.0, loopback 127.0.0.1.
Changed by user: jdoe (CORP\\jdoe) at 12:30:45, chassis serial FDO21120U8X.
"tenant": "ORION", "password": "hunter22pass", mail noc@bank.co.il, see https://www.cisco.com/c/en/us.
The ORION tenant also appears in tenant common. VS name: vs-payments-443 pool: pool_pay
IPv6 2a01:111:4:5::10 next to fe80::1. https://avi/api/virtualservice/virtualservice-1a2b#vs-payments-443
"""
REAL = ["ORION", "Payments", "web-prod", "DC1", "apic1.dc1.corp.local", "10.20.30.41", "00:50:56:AB:CD:EF",
        "bd_web_prod", "ORION-vrf", "10.20.30.1", "10.20.31.5", "jdoe", "CORP", "FDO21120U8X", "hunter22pass",
        "noc@bank.co.il", "vs-payments-443", "pool_pay", "2a01:111:4:5::10"]
KEPT = ["F0467", "node-101", "eth1/12", "6.0(7e)", "255.255.255.0", "127.0.0.1", "www.cisco.com", "tenant common",
        "fe80::1", "uni/tn-"]


def _rules(**kw) -> S.Rules:
    r = S.load_rules()
    for k, v in kw.items():
        setattr(r, k, v)
    return r


def test_every_real_name_is_masked_and_what_tac_needs_stays():
    res = S.sanitize(REPORT, _rules())
    for real in REAL:
        assert not re.search(rf"(?<![\w-]){re.escape(real)}(?![\w-])", res.text, re.I), real
    for keep in KEPT:
        assert keep in res.text, keep
    assert res.secrets == 1 and "<redacted>" in res.text
    assert not any(e["kind"] == "secret" or "hunter22" in e["real"] for e in res.mapping.rows())
    assert S.leak_check(res.text, res.mapping, _rules()) == []


def test_same_name_same_placeholder_and_subnets_keep_their_shape():
    res = S.sanitize(REPORT, _rules())
    t = {e["real"]: e["token"] for e in res.mapping.rows()}
    assert t["ORION"] == "TENANT-1" and res.text.count("TENANT-1") == 3  # DN, JSON and prose
    assert "uni/tn-TENANT-1/ap-AP-1/epg-EPG-1" in res.text
    assert t["vs-payments-443"] == "VS-1" and res.text.count("VS-1") == 2  # label and Avi ref
    assert t["jdoe"] == "USER-1" and "DOMAIN-1\\USER-1" in res.text
    # .41 and .1 share a /24 and still do; .31.5 is another subnet and still is
    assert t["10.20.30.41/24"] == "198.18.0.41/24" and t["10.20.30.1"] == "198.18.0.1" and t["10.20.31.5"] == "198.18.1.5"
    assert t["2a01:111:4:5::10"].startswith("2001:db8:")
    assert t["00:50:56:AB:CD:EF"].startswith("02:00:00:")
    assert t["apic1.dc1.corp.local"].endswith(".example.net") and t["noc@bank.co.il"].endswith("@example.net")


def test_existing_placeholders_are_reused_and_tac_reply_reads_back():
    res = S.sanitize(REPORT, _rules())
    again = S.sanitize("tenant ORION, host 10.20.30.99 and new tenant tn-NEPTUNE", _rules(), res.mapping)
    assert "TENANT-1" in again.text and "198.18.0.99" in again.text and "TENANT-2" in again.text
    reply, n = S.reveal("Please collect techsupport from TENANT-1 / EPG-1 and ping 198.18.0.77 from 198.18.0.41.", res.mapping)
    assert reply == "Please collect techsupport from ORION / web-prod and ping 10.20.30.77 from 10.20.30.41." and n == 4


def test_leak_check_catches_a_real_name_put_back_and_unmasked_addresses():
    res = S.sanitize(REPORT, _rules())
    hits = S.leak_check(res.text + "\nTAC asked about ORION and 10.9.9.9 and password=abc12345\n", res.mapping, _rules())
    rules = {h["rule"] for h in hits}
    assert "real tenant still in the text" in rules and any(r.startswith("unmasked ip") for r in rules)
    assert any("secret" in r for r in rules)
    assert all(h["line"] == 10 for h in hits)


def test_rules_file_glossary_denylist_and_switches(tmp_path, monkeypatch):
    (tmp_path / "sanitize.yaml").write_text(
        "mask: {mac: false}\nip_mode: token\ninternal_domains: [bank]\nkeep: [web-prod]\n"
        "terms:\n  - {text: Acme Bank, kind: customer}\n  - {regex: '\\bLAB-[0-9]+\\b', kind: host}\n")
    (tmp_path / "glossary.yaml").write_text("terms:\n  - {name: NEPTUNE, kind: application, aliases: [NPT]}\n"
                                           "  - {name: core, public: true}\n")
    deny = tmp_path / "deny.txt"
    deny.write_text("# real names\nsecret-dc\\d\n")
    monkeypatch.setattr(get_settings(), "import_dir", str(tmp_path))
    monkeypatch.setenv("MAMBA_DENYLIST_FILE", str(deny))
    from app.ingestion import glossary

    glossary._cache = None if hasattr(glossary, "_cache") else None  # noqa: SLF001
    r = S.load_rules()
    assert r.file.endswith("sanitize.yaml") and not r.error and r.ip_mode == "token"
    assert r.sources["file"] == 2 and r.sources["denylist"] == 1
    text = ("Acme Bank app NEPTUNE (NPT) on LAB-7 in secret-dc2, epg uni/tn-X1/ap-a/epg-web-prod, core switch, "
            "mac 00:50:56:aa:bb:cc host 10.1.1.1, nas.bank")
    res = S.sanitize(text, r)
    for gone in ("Acme Bank", "NEPTUNE", "NPT", "LAB-7", "secret-dc2", "10.1.1.1", "nas.bank"):
        assert gone not in res.text, gone
    assert "web-prod" in res.text and "core switch" in res.text and "00:50:56:aa:bb:cc" in res.text
    assert "CUSTOMER-1" in res.text and "IP-1" in res.text
    assert "app APP-1 (APP-1)" in res.text  # an alias shares its name's placeholder


def test_a_broken_rules_file_keeps_the_defaults_on(tmp_path, monkeypatch):
    (tmp_path / "sanitize.yaml").write_text("mask: [this is: not valid")
    monkeypatch.setattr(get_settings(), "import_dir", str(tmp_path))
    r = S.load_rules()
    assert r.error and all(r.mask.values())
    assert "10.1.1.1" not in S.sanitize("host 10.1.1.1", r).text


def test_prose_is_not_mangled():
    text = ("The tenant is down because the EPG lost its path. Check the contract between the EPGs and run "
            "`show endpoint`. See app.py and README.md, Node.js 20, e.g. fvBD.name; version 4.2.7.1.")
    res = S.sanitize(text, _rules())
    assert res.text == text, res.text


# ------------------------------------------------------------------ API ---- #
def _login(c, user="engineer"):
    tok = c.post("/api/auth/login", json={"username": user, "password": "mamba"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_review_approve_export_flow():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        h = _login(c)
        r = c.post("/api/tac-reports", json={"source": "paste", "text": REPORT, "vendor": "cisco"}, headers=h)
        assert r.status_code == 200, r.text
        rep = r.json()
        rid = rep["id"]
        assert rep["leak_count"] == 0 and rep["status"] == "draft" and rep["masked"] >= 15
        assert "ORION" in rep["original"] and "ORION" not in rep["sanitized"] and "ORION" not in rep["safe_title"]
        assert any(e["real"] == "ORION" and e["token"] == "TENANT-1" for e in rep["mapping"])
        # not approved yet: no export
        assert c.get(f"/api/tac-reports/{rid}/export", headers=h).status_code == 409
        # a hand edit that puts a real name back blocks approval
        r = c.patch(f"/api/tac-reports/{rid}", json={"sanitized": rep["sanitized"] + "\nAlso ORION.\n"}, headers=h)
        assert r.json()["edited"] and r.json()["leak_count"] == 1
        assert c.post(f"/api/tac-reports/{rid}/approve", headers=h).status_code == 409
        # sanitizing again from the original drops the hand edit; mask a word the rules missed
        r = c.post(f"/api/tac-reports/{rid}/word", json={"text": "techsupport-bundle", "action": "mask"}, headers=h)
        assert r.json()["leak_count"] == 0 and not r.json()["edited"]
        r = c.post(f"/api/tac-reports/{rid}/word", json={"text": "Payments", "action": "keep"}, headers=h)
        assert "ap-Payments" in r.json()["sanitized"] and "ap-AP-1" not in r.json()["sanitized"]
        r = c.post(f"/api/tac-reports/{rid}/word", json={"text": "Payments", "action": "mask", "kind": "ap"}, headers=h)
        assert "ap-AP-1" in r.json()["sanitized"]  # the placeholder it had before, never reused for another name
        assert c.post(f"/api/tac-reports/{rid}/approve", headers=h).json()["status"] == "approved"
        r = c.get(f"/api/tac-reports/{rid}/export?fmt=md", headers=h)
        assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
        assert all(not re.search(rf"(?<![\w-]){re.escape(x)}(?![\w-])", r.text, re.I) for x in REAL)
        assert "Vendor: Cisco" in r.text and "TENANT-1" in r.text
        assert c.get(f"/api/tac-reports/{rid}", headers=h).json()["status"] == "exported"
        back = c.post(f"/api/tac-reports/{rid}/reveal", json={"text": "TAC: check TENANT-1 BD-1"}, headers=h).json()
        assert back["text"] == "TAC: check ORION bd_web_prod"
        listed = c.get("/api/tac-reports", headers=h).json()["reports"]
        assert listed[0]["id"] == rid and "original" not in listed[0] and "mapping" not in listed[0]


def test_new_rules_after_approval_send_it_back_to_review():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        h, ha = _login(c), _login(c, "admin")
        rid = c.post("/api/tac-reports", json={"text": "Leaf-101 in ZEPHYRA lost BGP."}, headers=h).json()["id"]
        assert c.post(f"/api/tac-reports/{rid}/approve", headers=h).status_code == 200
        t = c.post("/api/tac-reports/rules/terms", json={"text": "ZEPHYRA", "kind": "site"}, headers=h).json()
        assert c.get(f"/api/tac-reports/{rid}/export", headers=h).status_code == 409
        assert c.get(f"/api/tac-reports/{rid}", headers=h).json()["status"] == "draft"
        r = c.post(f"/api/tac-reports/{rid}/resanitize", headers=h).json()
        assert "SITE-1" in r["sanitized"] and r["leak_count"] == 0
        assert any(x["text"] == "ZEPHYRA" for x in c.get("/api/tac-reports/rules", headers=h).json()["terms"])
        # only admins keep words for good, or remove a rule
        assert c.post("/api/tac-reports/rules/terms", json={"text": "core", "action": "keep"}, headers=h).status_code == 403
        assert c.post(f"/api/tac-reports/rules/terms/{t['id']}/remove", headers=h).status_code == 403
        assert c.post(f"/api/tac-reports/rules/terms/{t['id']}/remove", headers=ha).status_code == 200


def test_four_eyes_and_viewers(monkeypatch):
    monkeypatch.setattr(get_settings(), "tac_four_eyes", True)
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        h, h2, hv = _login(c), _login(c, "admin"), _login(c, "viewer")
        rid = c.post("/api/tac-reports", json={"text": "tenant ORION2 is flapping"}, headers=h).json()["id"]
        assert c.post(f"/api/tac-reports/{rid}/approve", headers=h).status_code == 403
        assert c.post(f"/api/tac-reports/{rid}/approve", headers=h2).status_code == 200
        assert c.post("/api/tac-reports", json={"text": "x" * 20}, headers=hv).status_code == 403
        assert c.get(f"/api/tac-reports/{rid}/export", headers=hv).status_code == 403


def test_sources_chat_alert_environment():
    async def seed():
        async with session_scope() as s:
            q = ChatTurn(conversation_id="tac-1", username="engineer", role="user", content="Why is EPG web-prod in ORION down?")
            a = ChatTurn(conversation_id="tac-1", username="engineer", role="assistant",
                         content="uni/tn-ORION/ap-Payments/epg-web-prod has no path; leaf 10.0.0.11 is down.")
            al = Alert(fingerprint="tac-test-1", source=AlertSource.aci, severity=Severity.critical,
                       state=AlertState.verified, title="Path down on epg-web-prod",
                       object_dn="uni/tn-ORION/ap-Payments/epg-web-prod", detail="F0467 seen by admin on 10.0.0.11",
                       raw={"code": "F0467", "descr": "Configuration failed for uni/tn-ORION"})
            s.add_all([q, a, al])
            await s.commit()
            return a.id, al.id

    turn_id, alert_id = asyncio.run(seed())
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        h = _login(c)
        r = c.post("/api/tac-reports", json={"source": "chat", "ref": str(turn_id)}, headers=h).json()
        assert "## Question" in r["original"] and "ORION" not in r["sanitized"] and "TENANT-1" in r["sanitized"]
        assert "ORION" not in r["safe_title"] and r["leak_count"] == 0
        r = c.post("/api/tac-reports", json={"source": "alert", "ref": str(alert_id), "style": "tac_case",
                                              "vendor": "cisco"}, headers=h).json()
        assert "## Problem description" in r["original"] and "F0467" in r["sanitized"]
        assert "ORION" not in r["sanitized"] and "10.0.0.11" not in r["sanitized"] and r["leak_count"] == 0
        r = c.post("/api/tac-reports", json={"source": "environment"}, headers=h).json()
        assert r["title"] == "Environment state" and r["leak_count"] == 0
        assert c.post("/api/tac-reports", json={"source": "chat", "ref": "999999"}, headers=h).status_code == 404
        assert c.post("/api/tac-reports", json={"source": "alert"}, headers=h).status_code == 422


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_paste_is_refused(text):
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        assert c.post("/api/tac-reports", json={"text": text}, headers=_login(c)).status_code == 422


def test_a_name_inside_a_compound_name_is_masked_too():
    res = S.sanitize("Tenant tn-ORION uses domain phys-ORION, BD ORION_BD and ORION.prod; ORIONX is another name.", _rules())
    assert "ORION" not in res.text.replace("ORIONX", "")
    assert "phys-TENANT-1" in res.text and "ORIONX" in res.text
    # and the leak check sees it the same way
    assert S.leak_check("domain phys-ORION", res.mapping, _rules())


def test_the_documented_example_rules_file_is_valid():
    from pathlib import Path

    import yaml

    data = yaml.safe_load((Path(__file__).resolve().parents[2] / "docs" / "sanitize.yaml.example").read_text())
    r = S.parse_rules(data)
    assert not r.error and len(r.terms) == 2 and "corp.local" in r.internal_domains
