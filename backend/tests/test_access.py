"""Access levels from AD groups, the Access page API, and PC token revocation."""

from fastapi.testclient import TestClient

from app.auth import ad_ldap
from app.config import get_settings
from app.main import app


def _login(c, user):
    r = c.post("/api/auth/login", json={"username": user, "password": "mamba"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_group_rules_pick_the_highest_level(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "ldap_admin_group", "NOC-Leads; CN=Infra Admins,OU=Groups,DC=corp,DC=local")
    monkeypatch.setattr(s, "ldap_engineer_group", "Net-Eng")
    monkeypatch.setattr(s, "ldap_viewer_group", "")
    rules = ad_ldap.env_rules()
    assert ("CN=Infra Admins,OU=Groups,DC=corp,DC=local", "admin") in rules and ("NOC-Leads", "admin") in rules
    assert not any(r == "viewer" for _, r in rules)  # empty setting = no viewer level
    extra = [("Helpdesk", "viewer")]
    assert ad_ldap.best_role(["net-eng"], rules + extra) == "engineer"  # case-insensitive
    assert ad_ldap.best_role(["Helpdesk", "Net-Eng"], rules + extra) == "engineer"
    assert ad_ldap.best_role(["Helpdesk"], rules + extra) == "viewer"
    assert ad_ldap.best_role(["Someone-Else"], rules + extra) is None


def test_viewer_is_read_only_but_can_ask():
    with TestClient(app) as c:
        v = _login(c, "viewer.dana")
        assert c.get("/api/auth/me", headers=v).json()["role"] == "viewer"
        assert c.get("/api/alerts", headers=v).status_code == 200
        assert c.post("/api/tasks", headers=v, json={"title": "x"}).status_code == 403
        assert c.post("/api/knowledge/teach", headers=v, json={"text": "x", "title": "x"}).status_code == 403
        assert c.post("/api/suggestions/1/dismiss", headers=v).status_code == 403
        assert c.post("/api/memory/proposals", headers=v, json={"content": "x"}).status_code == 403
        r = c.post("/api/chat", headers=v, json={"message": "what is critical right now?"})
        assert r.status_code == 200


def test_access_overview_and_admin_rules():
    with TestClient(app) as c:
        eng, adm = _login(c, "engineer.ron"), _login(c, "admin.vivien")
        o = c.get("/api/access", headers=eng).json()
        assert [lvl["role"] for lvl in o["levels"]] == ["viewer", "engineer", "admin"]
        assert any(r["source"] == "config" and r["role"] == "admin" for r in o["rules"])
        assert "users" not in o and "tokens" not in o  # admin-only parts
        assert c.post("/api/access/rules", headers=eng, json={"group": "Helpdesk", "role": "viewer"}).status_code == 403

        r = c.post("/api/access/rules", headers=adm, json={"group": "Helpdesk", "role": "viewer", "note": "L1"})
        assert r.status_code == 200, r.text
        rid = r.json()["id"]
        assert c.post("/api/access/rules", headers=adm, json={"group": "Helpdesk", "role": "admin"}).status_code == 409
        dup = {"group": "Mamba-Admins", "role": "viewer"}  # already in the install config
        assert c.post("/api/access/rules", headers=adm, json=dup).status_code == 409
        assert c.post("/api/access/rules", headers=adm, json={"group": "x)(cn=*", "role": "viewer"}).status_code == 400
        assert c.post("/api/access/rules", headers=adm, json={"group": "G", "role": "root"}).status_code == 400
        o = c.get("/api/access", headers=adm).json()
        assert any(r["group"] == "Helpdesk" and r["source"] == "page" for r in o["rules"])
        assert any(u["username"] == "engineer.ron" and u["logins"] >= 1 for u in o["users"])
        assert any(e["action"] == "access.rule.added" for e in o["events"])
        assert c.delete(f"/api/access/rules/{rid}", headers=adm).status_code == 200
        assert not any(r["group"] == "Helpdesk" for r in c.get("/api/access", headers=adm).json()["rules"])


def test_revoked_pc_token_is_refused_at_once():
    with TestClient(app) as c:
        eng, adm = _login(c, "engineer.tal"), _login(c, "admin.vivien")
        tok = c.post("/api/auth/mcp-token", headers=eng).json()["token"]
        mcp = {"Authorization": f"Bearer {tok}"}
        assert c.get("/api/alerts", headers=mcp).status_code == 200
        mine = c.get("/api/access", headers=eng).json()["my_tokens"]
        assert mine and mine[0]["state"] == "active"
        # another engineer can't revoke it; an admin can
        other = _login(c, "engineer.noa")
        assert c.post(f"/api/access/tokens/{mine[0]['id']}/revoke", headers=other).status_code == 404
        assert c.post(f"/api/access/tokens/{mine[0]['id']}/revoke", headers=adm).status_code == 200
        assert c.get("/api/alerts", headers=mcp).status_code == 401
        assert c.post("/mcp/", headers=mcp, json={}).status_code == 401
        assert c.get("/api/access", headers=eng).json()["my_tokens"][0]["state"] == "revoked"


def test_group_names_are_cleaned_and_compared_loosely():
    from app.auth import ad_ldap
    assert ad_ldap.groups_of('\u200fצוות ממבה\u200f ; "Net-Eng" ;; ') == ["צוות ממבה", "Net-Eng"]
    assert ad_ldap.group_key("CN=A b, OU=X ,DC=corp") == ad_ldap.group_key("cn=a B,ou=x,dc=CORP")
    assert ad_ldap.best_role(["CN=Ops,OU=T,DC=c"], [("cn=ops, ou=t, dc=c", "engineer")]) == "engineer"


def test_tls_hints_name_the_fix():
    from app.auth import ad_ldap
    assert "root CA" in ad_ldap._tls_hint(Exception("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer"))
    assert "FQDN" in ad_ldap._tls_hint(Exception("Hostname mismatch, certificate is not valid for 'corp.local'"))
    refused = Exception("socket connection error while opening: [Errno 111] Connection refused")
    assert "port" in ad_ldap._tls_hint(refused)
