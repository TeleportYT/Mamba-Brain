#!/usr/bin/env bash
# A throwaway Samba Active Directory DC for testing real AD logins (LDAPS + StartTLS, nested groups).
#   ci/samba-ad.sh            -> dc1.corp.local on 127.0.0.1:1636 (ldaps) and :1389 (ldap+StartTLS)
# Writes the DC's CA to /tmp/samba-ca.pem. Users: alice (Mamba-Leads -> Mamba-Admins), bob (Mamba-Engineers),
# carol (only in the Hebrew group "צוות ממבה" under OU=Teams,OU=Net,OU=IT,OU=HQ, not configured by default),
# dana (Hebrew display name, in no group), olduser (disabled). Group "NOC (HQ)" has brackets in its name.
# Then: MAMBA_TEST_AD_URL=ldaps://dc1.corp.local:1636 MAMBA_TEST_AD_CA=/tmp/samba-ca.pem
#   pytest tests/test_ldap_ad.py
set -euo pipefail
IMAGE=instantlinux/samba-dc:latest
SEC="$(mktemp -d)"
echo 'Adm1n-Passw0rd!' > "$SEC/samba-admin-password"
docker rm -f samba-dc >/dev/null 2>&1 || true
docker run -d --name samba-dc --hostname dc1 --privileged -e REALM=corp.local -e WORKGROUP=CORP \
  -e BIND_INTERFACES_ONLY=no -v "$SEC:/run/secrets:ro" -p 127.0.0.1:1636:636 -p 127.0.0.1:1389:389 "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
  docker exec samba-dc test -f /var/lib/samba/private/tls/ca.pem 2>/dev/null \
    && docker exec samba-dc samba-tool user list >/dev/null 2>&1 && break
  sleep 2
done
X=(docker exec samba-dc samba-tool)
"${X[@]}" user create alice 'Al1ce-Passw0rd!' --given-name=Alice --surname=Levi >/dev/null
"${X[@]}" user create bob 'B0b-Passw0rd!xx' >/dev/null
"${X[@]}" user create carol 'Car0l-Passw0rd!' >/dev/null
for g in Mamba-Admins Mamba-Engineers Mamba-Leads; do "${X[@]}" group add "$g" >/dev/null; done
"${X[@]}" group addmembers Mamba-Leads alice >/dev/null
"${X[@]}" group addmembers Mamba-Admins Mamba-Leads >/dev/null
"${X[@]}" group addmembers Mamba-Engineers bob >/dev/null
# A Hebrew-named group four OUs deep (like real sites): carol is in it, and it is not configured by default
for ou in "OU=HQ" "OU=IT,OU=HQ" "OU=Net,OU=IT,OU=HQ" "OU=Teams,OU=Net,OU=IT,OU=HQ"; do "${X[@]}" ou add "$ou" >/dev/null; done
"${X[@]}" group add "צוות ממבה" --groupou="OU=Teams,OU=Net,OU=IT,OU=HQ" >/dev/null
"${X[@]}" group addmembers "צוות ממבה" carol >/dev/null
"${X[@]}" user create dana 'Dan4-Passw0rd!' --given-name=דנה --surname=כהן --mail-address=dana.cohen@corp.local \
  --userou="OU=Teams,OU=Net,OU=IT,OU=HQ" >/dev/null
"${X[@]}" user create olduser '0ld-Passw0rd!x' >/dev/null
"${X[@]}" user disable olduser >/dev/null
"${X[@]}" group add "NOC (HQ)" --groupou="OU=IT,OU=HQ" --description="Night operations" >/dev/null
docker cp samba-dc:/var/lib/samba/private/tls/ca.pem /tmp/samba-ca.pem
grep -q "dc1.corp.local" /etc/hosts || echo "127.0.0.1 dc1.corp.local" | sudo tee -a /etc/hosts >/dev/null
for _ in $(seq 1 30); do
  openssl s_client -connect 127.0.0.1:1636 -CAfile /tmp/samba-ca.pem </dev/null 2>/dev/null | grep -q "Verify return code: 0" && break
  sleep 2
done
echo "samba AD ready: dc1.corp.local (ldaps :1636, ldap+StartTLS :1389), CA /tmp/samba-ca.pem"
