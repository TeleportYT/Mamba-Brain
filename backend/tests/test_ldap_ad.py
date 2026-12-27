"""Real Active Directory login, against a Samba AD DC (CI starts one; see .github/workflows/ci.yml).

Skipped unless MAMBA_TEST_AD_URL is set, e.g.:
  MAMBA_TEST_AD_URL=ldaps://dc1.corp.local:1636 MAMBA_TEST_AD_CA=/tmp/samba-ca.pem pytest tests/test_ldap_ad.py

Directory layout seeded by ci/seed-samba.sh: alice -> Mamba-Leads -> Mamba-Admins (nested),
bob -> Mamba-Engineers, carol in no Mamba group.
"""

import os

import pytest

from app.auth import ad_ldap
from app.config import get_settings

AD_URL = os.environ.get("MAMBA_TEST_AD_URL")
pytestmark = pytest.mark.skipif(not AD_URL, reason="no test AD (set MAMBA_TEST_AD_URL)")


@pytest.fixture(autouse=True)
def ad_settings(monkeypatch):
    s = get_settings()
    for k, v in {"ldap_url": AD_URL, "ldap_base_dn": "DC=corp,DC=local", "ldap_user_domain": "CORP",
                 "ca_bundle": os.environ.get("MAMBA_TEST_AD_CA", "/certs/ca.pem")}.items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setattr(s, "auth_mode", "ldap")
    monkeypatch.setattr(s, "demo_mode", False)
    monkeypatch.setattr(s, "ldap_upn_suffix", "")


def test_nested_group_admin_with_domain_name():
    p = ad_ldap._ldap_authenticate_sync("CORP\\alice", "Al1ce-Passw0rd!")
    assert (p.username, p.role, p.display_name) == ("alice", "admin", "Alice Levi")


def test_engineer_with_upn_and_plain_name(monkeypatch):
    assert ad_ldap._ldap_authenticate_sync("bob@corp.local", "B0b-Passw0rd!xx").role == "engineer"
    monkeypatch.setattr(get_settings(), "ldap_upn_suffix", "corp.local")
    assert ad_ldap._ldap_authenticate_sync("bob", "B0b-Passw0rd!xx").role == "engineer"


def test_refusals():
    with pytest.raises(ad_ldap.AuthError, match="not a member"):
        ad_ldap._ldap_authenticate_sync("carol", "Car0l-Passw0rd!")
    with pytest.raises(ad_ldap.AuthError, match="invalid credentials"):
        ad_ldap._ldap_authenticate_sync("alice", "wrong-password")
    with pytest.raises(ad_ldap.AuthError, match="empty password"):
        ad_ldap._ldap_authenticate_sync("alice", "")


def test_untrusted_directory_certificate_is_refused(monkeypatch, tmp_path):
    other = tmp_path / "other-ca.pem"
    other.write_text(open(os.path.join(os.path.dirname(__file__), "..", "..", "tls", "ca.pem")).read()
                     if os.path.exists(os.path.join(os.path.dirname(__file__), "..", "..", "tls", "ca.pem"))
                     else "")
    if not other.read_text():
        pytest.skip("no second CA available")
    monkeypatch.setattr(get_settings(), "ca_bundle", str(other))
    with pytest.raises(ad_ldap.AuthError):
        ad_ldap._ldap_authenticate_sync("alice", "Al1ce-Passw0rd!")


def test_group_lists_dns_and_page_rules(monkeypatch):
    s = get_settings()
    # several groups with ';', one given as a full DN; the nested chain still works
    monkeypatch.setattr(s, "ldap_admin_group", "No-Such-Group; CN=Mamba-Admins,CN=Users,DC=corp,DC=local")
    p = ad_ldap._ldap_authenticate_sync("alice", "Al1ce-Passw0rd!")
    assert p.role == "admin" and "CN=Mamba-Admins,CN=Users,DC=corp,DC=local" in p.groups
    # a rule added on the Access page lifts bob to admin
    lift = [ad_ldap.Rule("Mamba-Engineers", "admin")]
    assert ad_ldap._ldap_authenticate_sync("bob", "B0b-Passw0rd!xx", lift).role == "admin"


def test_viewer_level(monkeypatch):
    monkeypatch.setattr(get_settings(), "ldap_viewer_group", "Mamba-Leads")  # alice is in it, carol is not
    monkeypatch.setattr(get_settings(), "ldap_admin_group", "Nobody-Here")
    assert ad_ldap._ldap_authenticate_sync("alice", "Al1ce-Passw0rd!").role == "viewer"


def test_hebrew_group_deep_in_ous_with_copy_paste_noise(monkeypatch):
    """Real sites: a Hebrew CN four OUs deep, pasted from Windows with direction marks, quotes, odd spacing."""
    s = get_settings()
    dn = "CN=צוות ממבה,OU=Teams,OU=Net,OU=IT,OU=HQ,DC=corp,DC=local"
    spaced = "cn=צוות ממבה, ou=Teams, ou=Net, ou=IT, ou=HQ, dc=corp, dc=local"
    for value in ("צוות ממבה", "\u200fצוות ממבה\u200f ", '"צוות  ממבה"', spaced, f"Nobody; \u202b{dn}\u202c"):
        monkeypatch.setattr(s, "ldap_admin_group", value)
        assert ad_ldap._ldap_authenticate_sync("carol", "Car0l-Passw0rd!").role == "admin", repr(value)


def test_refusal_logs_what_ad_returned(caplog):
    with caplog.at_level("WARNING", logger="mamba.auth"), pytest.raises(ad_ldap.AuthError):
        ad_ldap._ldap_authenticate_sync("carol", "Car0l-Passw0rd!")
    assert "צוות ממבה" in caplog.text and "Mamba-Admins" in caplog.text


def _find(q, kind="all"):
    from app.auth import directory
    kinds = ["group", "user"] if kind == "all" else [kind]
    return directory._search_sync(directory.clean_query(q), kinds, "alice", "Al1ce-Passw0rd!")["results"]


def test_finder_finds_hebrew_groups_and_people():
    g = _find("\u200fממבה", "group")
    assert [(r["name"], r["place"]) for r in g] == [("צוות ממבה", "HQ / IT / Net / Teams")]
    assert g[0]["object_id"] and not g[0]["unusable"]
    for q in ("דנה", "כהן דנה", "DANA", "dana.cohen@corp", "CORP\\dana", "\u202bדנה\u202c כהן"):
        assert [r["account"] for r in _find(q, "user")] == ["dana"], repr(q)
    assert _find(g[0]["dn"])[0]["name"] == "צוות ממבה"  # a pasted DN
    assert _find("NOC (HQ)")[0]["name"] == "NOC (HQ)"
    assert _find("x)(cn=*") == []
    assert _find("olduser")[0]["disabled"] is True
    assert next(r for r in _find("Domain Users") if r["account"] == "Domain Users")["unusable"] is True
    assert {r["kind"] for r in _find("mamba")} == {"group"}


def test_finder_caps_the_answer(monkeypatch):
    from app.auth import directory
    monkeypatch.setattr(directory, "LIMIT", 2)
    out = directory._search_sync("mamba", ["group"], "alice", "Al1ce-Passw0rd!")
    assert out["more"] and len(out["results"]) == 2


def test_finder_wrong_password():
    from app.auth import directory
    with pytest.raises(ad_ldap.AuthError, match="invalid credentials"):
        directory._search_sync("mamba", ["group"], "alice", "wrong")


def test_rules_picked_in_the_finder_let_people_in():
    dana, team = _find("dana", "user")[0], _find("ממבה", "group")[0]
    with pytest.raises(ad_ldap.AuthError, match="not a member"):
        ad_ldap._ldap_authenticate_sync("dana", "Dan4-Passw0rd!")
    by_id = ad_ldap.Rule(dana["account"], "engineer", "user", dana["object_id"], dana["name"])
    p = ad_ldap._ldap_authenticate_sync("dana", "Dan4-Passw0rd!", [by_id])
    assert (p.role, p.display_name, p.groups) == ("engineer", "דנה כהן", ("Personal permission (dana)",))
    assert ad_ldap._ldap_authenticate_sync("CORP\\dana", "Dan4-Passw0rd!",
                                           [ad_ldap.Rule("dana", "viewer", "user")]).role == "viewer"
    # the group rule still matches by id when its stored DN is out of date (the group was moved)
    moved = ad_ldap.Rule("CN=old,DC=corp", "viewer", "group", team["object_id"], team["name"])
    p = ad_ldap._ldap_authenticate_sync("carol", "Car0l-Passw0rd!", [moved])
    assert (p.role, p.groups, p.display_name) == ("viewer", ("צוות ממבה",), "carol")  # carol has no display name
    other = ad_ldap.Rule("dana", "admin", "user", _find("bob", "user")[0]["object_id"])
    with pytest.raises(ad_ldap.AuthError, match="not a member"):  # same name, but picked for another account
        ad_ldap._ldap_authenticate_sync("dana", "Dan4-Passw0rd!", [other])
