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
    assert ad_ldap._ldap_authenticate_sync("bob", "B0b-Passw0rd!xx", [("Mamba-Engineers", "admin")]).role == "admin"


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
