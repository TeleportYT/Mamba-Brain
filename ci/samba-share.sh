#!/usr/bin/env bash
# A throwaway Samba file server with one read-only share, for testing the share source for real
# (login, SMB3 encryption, folder browse, chosen and excluded folders, read-only open, a Confluence export on it).
#   sudo apt-get install -y samba   (CI does this)
#   ci/samba-share.sh   -> \\127.0.0.1\NetEng, user mambaro
#   MAMBA_TEST_SMB='["127.0.0.1","NetEng","mambaro","Ro-Passw0rd!"]' pytest tests/test_knowledge_sources.py -k samba
set -euo pipefail
D=/tmp/mamba-smb
# installing samba starts the distro's own smbd on :445 (guest mapping on): stop it so only ours answers
sudo systemctl stop smbd nmbd samba-ad-dc 2>/dev/null || true
sudo pkill -x smbd 2>/dev/null || true
sleep 1
sudo rm -rf "$D"
mkdir -p "$D"/{share/Runbooks/Old,share/HLD/Confluence,share/Personal,state,private,lock,cache,pid,log,ncalrpc}
echo "# RB 1"$'\n'"restart the pool member" > "$D/share/Runbooks/rb-1.md"
echo "# RB 0"$'\n'"old" > "$D/share/Runbooks/Old/rb-0.md"
echo "# HLD"$'\n'"border leaves" > "$D/share/HLD/hld.md"
echo "# CV" > "$D/share/Personal/cv.md"
python3 - "$D/share/HLD/Confluence/NET.zip" <<'PY'
import sys, zipfile
page = ('<html><head><title>NET : Border leaf design</title></head><body><h1 id="title-heading"><span id="title-text">'
        'Network Engineering : Border leaf design</span></h1><div id="main-content" class="wiki-content group">'
        '<p>Border leaves node-201 and node-202 carry every L3Out.</p></div></body></html>')
with zipfile.ZipFile(sys.argv[1], "w") as z:
    z.writestr("NET/Border-leaf-design_1001.html", page)
    z.writestr("NET/index.html", "<html><body>index</body></html>")
PY
cat > "$D/smb.conf" <<CONF
[global]
  workgroup = CORP
  server role = standalone server
  map to guest = never
  server min protocol = SMB3
  server smb encrypt = desired
  state directory = $D/state
  private dir = $D/private
  lock directory = $D/lock
  cache directory = $D/cache
  pid directory = $D/pid
  log file = $D/log/%m.log
  passdb backend = tdbsam:$D/private/passdb.tdb
  ncalrpc dir = $D/ncalrpc
  disable spoolss = yes
  load printers = no
[NetEng]
  path = $D/share
  read only = yes
  valid users = mambaro
CONF
id mambaro >/dev/null 2>&1 || sudo useradd -M -s /usr/sbin/nologin mambaro
sudo chmod -R a+rX "$D/share"
printf 'Ro-Passw0rd!\nRo-Passw0rd!\n' | sudo smbpasswd -c "$D/smb.conf" -s -a mambaro >/dev/null
sudo smbd -D -s "$D/smb.conf"
for _ in $(seq 1 30); do (exec 3<>/dev/tcp/127.0.0.1/445) 2>/dev/null && break; sleep 1; done
echo "samba share ready: \\\\127.0.0.1\\NetEng (user mambaro, read-only)"
