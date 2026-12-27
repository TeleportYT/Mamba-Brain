"""Access levels from AD groups, the Access page API, and PC token revocation."""

from fastapi.testclient import TestClient

from app.auth import ad_ldap
from app.config import get_settings
from app.main import app


def _login(c, user):
    r = c.post("/api/auth/login", json={"username": user, "password": "mamba"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _level(rules, *, sam="dana", user_id="", groups=(), group_ids=()):
    return ad_ldap.highest(ad_ldap.covering(rules, sam=sam, user_id=user_id, group_ids=set(group_ids),
                                            group_keys={ad_ldap.group_key(g) for g in groups}))


def test_group_rules_pick_the_highest_level(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "ldap_admin_group", "NOC-Leads; CN=Infra Admins,OU=Groups,DC=corp,DC=local")
    monkeypatch.setattr(s, "ldap_engineer_group", "Net-Eng")
    monkeypatch.setattr(s, "ldap_viewer_group", "")
    rules = ad_ldap.env_rules()
    assert ("CN=Infra Admins,OU=Groups,DC=corp,DC=local", "admin") in rules and ("NOC-Leads", "admin") in rules
    assert not any(r == "viewer" for _, r in rules)  # empty setting = no viewer level

    def level(*groups, extra=(("Helpdesk", "viewer"),)):
        return _level([ad_ldap.Rule(g, r) for g, r in [*rules, *extra]], groups=groups)

    assert level("net-eng") == "engineer"  # case-insensitive
    assert level("Helpdesk", "Net-Eng") == "engineer"
    assert level("Helpdesk") == "viewer"
    assert level("Someone-Else") is None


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
    assert _level([ad_ldap.Rule("cn=ops, ou=t, dc=c", "engineer")], groups=["CN=Ops,OU=T,DC=c"]) == "engineer"


def test_tls_hints_name_the_fix():
    from app.auth import ad_ldap
    assert "root CA" in ad_ldap._tls_hint(Exception("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer"))
    assert "FQDN" in ad_ldap._tls_hint(Exception("Hostname mismatch, certificate is not valid for 'corp.local'"))
    refused = Exception("socket connection error while opening: [Errno 111] Connection refused")
    assert "port" in ad_ldap._tls_hint(refused)


GUID = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"


def test_user_rules_and_object_ids():
    Rule = ad_ldap.Rule
    assert _level([Rule("CORP\\Dana", "engineer", "user")]) == "engineer"
    assert _level([Rule("dana@corp.local", "viewer", "user"), Rule("Ops", "admin")], groups=["Ops"]) == "admin"
    assert _level([Rule("dana", "admin", "user")], sam="dan") is None
    # a user rule never matches a group of the same name, nor the other way round
    assert _level([Rule("ops", "admin", "user")], groups=["ops"]) is None
    assert _level([Rule("dana", "admin", "group")]) is None
    # picked in the finder: the id decides, so a new account that reuses the name gets nothing
    picked = [Rule("dana", "admin", "user", GUID)]
    assert _level(picked, user_id=GUID) == "admin" and _level(picked, sam="dana.c", user_id=GUID) == "admin"
    assert _level(picked, user_id="another") is None and _level(picked) is None
    assert _level([Rule("CN=Old,DC=c", "viewer", "group", GUID)], groups=["CN=New,DC=c"], group_ids=[GUID]) == "viewer"


def test_admin_adds_a_user_rule():
    with TestClient(app) as c:
        adm = _login(c, "admin.vivien")

        def add(**kw):
            return c.post("/api/access/rules", headers=adm, json={"role": "engineer", "kind": "user", **kw})

        r = add(group="CORP\\Dana.C", label="\u200fדנה כהן", object_id=GUID)
        assert r.status_code == 200, r.text
        rule = next(x for x in c.get("/api/access", headers=adm).json()["rules"] if x["kind"] == "user")
        assert (rule["group"], rule["label"], rule["role"]) == ("dana.c", "דנה כהן", "engineer")
        assert add(group="dana.c@corp.local").status_code == 409
        assert add(group="renamed", object_id=GUID).status_code == 409
        assert add(group="CN=Dana,DC=corp").status_code == 400
        assert add(group="x", object_id="nope").status_code == 422
        # a group may share a user's name, and a group name may hold brackets
        g = [c.post("/api/access/rules", headers=adm, json={"group": n, "role": "viewer"})
             for n in ("dana.c", "NOC (HQ)")]
        assert [x.status_code for x in g] == [200, 200]
        for rid in (r.json()["id"], *(x.json()["id"] for x in g)):
            assert c.delete(f"/api/access/rules/{rid}", headers=adm).status_code == 200


def test_finder_in_demo_mode_is_admin_only():
    with TestClient(app) as c:
        eng, adm = _login(c, "engineer.ron"), _login(c, "admin.vivien")
        url = "/api/access/directory/search"
        assert c.post(url, headers=eng, json={"q": "dana"}).status_code == 403
        assert "finder" not in c.get("/api/access", headers=eng).json()["directory"]
        assert c.get("/api/access", headers=adm).json()["directory"]["finder"] == "demo"
        assert c.post(url, headers=adm, json={"q": "\u200fa "}).status_code == 400
        hits = c.post(url, headers=adm, json={"q": "\u200fכהן דנה"}).json()["results"]
        assert [(h["kind"], h["account"]) for h in hits] == [("user", "dana")]
        kinds = {h["kind"] for h in c.post(url, headers=adm, json={"q": "network", "kind": "group"}).json()["results"]}
        assert kinds == {"group"}


def test_finder_asks_for_the_password_and_never_signs_the_admin_out(monkeypatch):
    from app.auth import directory
    with TestClient(app) as c:
        adm = _login(c, "admin.vivien")
        s = get_settings()
        monkeypatch.setattr(s, "auth_mode", "ldap")
        monkeypatch.setattr(s, "ldap_url", "ldaps://dc1.corp.local")
        used = []

        def fake(q, kinds, username, password):
            used.append((username, password))
            raise ad_ldap.AuthError("invalid credentials")

        monkeypatch.setattr(directory, "_search_sync", fake)
        url = "/api/access/directory/search"
        assert c.get("/api/access", headers=adm).json()["directory"]["finder"] == "password"
        assert c.post(url, headers=adm, json={"q": "dana"}).status_code == 400 and not used
        r = c.post(url, headers=adm, json={"q": "dana", "password": "pw"})
        assert (r.status_code, r.json()["detail"]) == (502, "AD rejected your password")
        assert used == [("admin.vivien", "pw")]  # bound as the admin, tried once

        async def account():
            return "svc-lookup", "svc-pw"

        monkeypatch.setattr(directory, "_service_login", account)
        assert c.get("/api/access", headers=adm).json()["directory"]["finder"] == "account"
        assert "secret/mamba/ldap" in c.post(url, headers=adm, json={"q": "dana"}).json()["detail"]
        assert used[-1] == ("svc-lookup", "svc-pw")


def test_finder_filter_escapes_what_is_typed():
    from app.auth import directory
    f = directory.build_filter("group", "x)(cn=*")
    assert "x)(cn=*" not in f and "\\29\\28cn=\\2a" in f
    assert directory.build_filter("user", "CORP\\dana").count("dana") == 5 and "corp" not in \
        directory.build_filter("user", "CORP\\dana").lower()
    assert directory.build_filter("group", "cn=A, ou=B, dc=c").endswith("(distinguishedName=cn=A,ou=B,dc=c))")
    assert directory.place_of("CN=צוות ממבה,OU=Teams,OU=IT,DC=corp,DC=local") == "IT / Teams"
