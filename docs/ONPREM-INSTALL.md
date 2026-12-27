# Installing Mamba Brain on-prem (air-gapped)

One bundle, one import. Everything the closed network needs is inside it: all container images, the bge-m3 and
Docling models, the Mamba-Knowledge pack, the source (with `integrations/`, `skills/`, the templates and the
docs), `install.sh`, `preflight.sh`, the self-check and the contract test. Anything that differs per site is
set in `.env`, OpenBao or the `imports/`, `integrations/` and `skills/` folders, never in code.

Do the steps in order. Commands in steps 4 to 9 run on the target host as root (or a docker-group user).

**Windows host (Windows 11 / Server + Docker Desktop):** the same steps, with the PowerShell twins of the scripts.
See [Windows hosts](#windows-hosts-docker-desktop) at the end; everything else in this guide applies as written.

## 0. Check the target host first (before the import)

| Need | How to check |
|---|---|
| Linux x86_64 (amd64) | `uname -m` shows `x86_64` |
| 8+ cores, 32 GB RAM (16 GB minimum) | `nproc`, `free -g` |
| 20 GB free for `/opt/mamba-brain`, 40 GB for Docker, + 10 GB for the bundle while installing | `df -h /opt $(docker info -f '{{.DockerRootDir}}')` |
| Docker Engine with the compose v2 plugin | `docker version` and `docker compose version` |
| Ports 443 and 80 free (or set `MAMBA_HTTPS_PORT`/`MAMBA_HTTP_PORT`) | `ss -ltn` |
| NTP-synchronised clock (TLS and APIC signatures need it) | `timedatectl` |

**Docker is not in the bundle**: it is an OS package. If the host has no Docker, that is a separate import of
your OS's Docker packages, so check this before anything else.

Also get ready (none of it is code, all of it can be done after the import):

* A DNS name for Mamba (e.g. `mamba.dc.local`) pointing at the host, and a server certificate for it from the
  internal CA (`server.crt` with the full chain, `server.key`), plus the internal CA chain as `ca.pem`.
* Which existing AD groups get admin, engineer and (optionally) viewer access. No new groups are needed;
  yourself in an admin one.
* Read-only service accounts: APIC local user `mamba-ro` (`read-all`) with an X.509 cert named `mamba` on every
  APIC, Avi read-only user, Grafana Viewer service-account token, SMB read-only account, NDO read-only API key
  (optional), the LiteLLM virtual key (if LiteLLM needs one), SMTP relay login (only if the relay needs one).
* The LiteLLM URL (with `/v1`) and its model aliases (GLM for chat, Qwen for background jobs), and either a
  long-lived key for Mamba or the site's key login script (see `llm-auth/README.md`).

## 1. Get the bundle (internet PC)

The bundle is built by GitHub, not on the Mac: CI builds it on amd64 after the full simulated test passes, then
installs it once with its own `install.sh` to prove it works, and attaches it to a GitHub Release.

1. Make sure the GitHub secret `KNOWLEDGE_PACK_TOKEN` exists (repo Settings, Secrets and variables, Actions):
   a fine-grained PAT with read-only *Contents* on `Mamba-Knowledge`. Without it the bundle has no vendor
   knowledge pack (the run shows a warning).
2. Push a release tag from `main` (`git tag v0.3.0 && git push origin v0.3.0`), or run the *offline-bundle*
   workflow by hand. It takes about 1 to 1.5 hours.
3. Download every asset of the release (about 4 GB) to the external SSD, not the Mac's disk:
   `mamba-brain-<v>-offline.tar.part00`, `part01`, ..., `mamba-brain-<v>-offline.parts.sha256` and
   `HOW-TO-IMPORT-<v>.txt`. From the release page, or:

   ```bash
   cd "/Volumes/Vivi ssd" && mkdir -p mamba-import && cd mamba-import
   gh release download v0.3.0 -R TeleportYT/Mamba-Brain
   shasum -a 256 -c mamba-brain-0.3.0-offline.parts.sha256     # every line must say OK
   ```

Building it yourself (`offline/build-bundle.sh`) also works, but on an Apple Silicon Mac it emulates amd64 and
needs about 25 GB of free disk. Use CI.

## 2. Import (one transfer)

Carry the parts and the `.parts.sha256` file into the closed network through your approved import process.

## 3. Unpack on the target host

```bash
mkdir -p /var/tmp/mamba-import && cd /var/tmp/mamba-import      # copy the files here
sha256sum -c mamba-brain-0.3.0-offline.parts.sha256              # proves nothing changed in transit
cat mamba-brain-0.3.0-offline.tar.part* | tar -xf -
cd mamba-brain-0.3.0-offline
```

## 4. First install run (creates `.env`, then stops)

```bash
./install.sh --dir /opt/mamba-brain
```

It verifies every checksum and the CPU architecture, loads the images, installs the source, models and
knowledge pack into `/opt/mamba-brain`, creates `.env` (with `MAMBA_VERSION` set to this release) and lab TLS
certificates, and stops.

## 5. Configure (settings only)

1. **TLS:** replace the lab certificates with the internal CA's: `/opt/mamba-brain/tls/server.crt`,
   `server.key` and `ca.pem` (see `tls/README.md`).
2. **`/opt/mamba-brain/.env`:** every setting is explained in the file. At least:

   | Setting | Value |
   |---|---|
   | `MAMBA_HOSTNAME` | the DNS name in the server certificate |
   | `MAMBA_DEMO_MODE` | `false` |
   | `MAMBA_LLM_BASE_URL`, `MAMBA_LLM_MODEL`, `MAMBA_LLM_FAST_MODEL` | LiteLLM URL with `/v1`, the GLM alias, the Qwen alias |
   | `MAMBA_APIC_SITES` | `DC1=https://apic-dc1...,DC2=https://apic-dc2...` (one entry per APIC cluster). Only the starting list: after the first start, sites are managed on the **Sites** page |
   | `MAMBA_APIC_VERIFY_TLS`, `MAMBA_AVI_VERIFY_TLS` | `false` if the APICs / Avi use their self-signed certificates: they start with TLS "off", and you pin each certificate on the Sites page (step 9) |
   | `MAMBA_AVI_URL` or `MAMBA_AVI_SITES`, `MAMBA_AVI_API_VERSION`, `MAMBA_GRAFANA_URL`, `MAMBA_NDO_URL` | the controllers (`MAMBA_AVI_SITES=DC1=https://...,DC2=https://...` for several Avi controllers; leave NDO empty to skip it) |
   | `MAMBA_GRAFANA_VERIFY_TLS`, `MAMBA_NDO_VERIFY_TLS`, `MAMBA_LLM_VERIFY_TLS` | `false` only for systems with a self-signed or mismatched certificate (preflight shows WARN for them). Better: add the issuing CA to `tls/ca.pem` |
   | `MAMBA_INTEGRATIONS_DISABLED` | built-ins this site doesn't run, e.g. `grafana` |
   | `MAMBA_LDAP_URL`, `MAMBA_LDAP_BASE_DN`, `MAMBA_LDAP_USER_DOMAIN` | your AD (LDAPS) |
   | `MAMBA_LDAP_ADMIN_GROUP`, `MAMBA_LDAP_ENGINEER_GROUP`, `MAMBA_LDAP_VIEWER_GROUP` | existing AD groups per level, `;`-separated, each a CN or a full DN. Nested groups count, the highest level wins. Viewer is empty (off) by default |
   | `MAMBA_LLM_TOKEN_COMMAND` | only if LiteLLM keys come from a login script: `sh /app/llm-auth/get-token.sh` (script in `/opt/mamba-brain/llm-auth/`) |
   | `MAMBA_SMB_SERVER`, `MAMBA_SMB_SHARE`, `MAMBA_SMB_PATHS` | the team's document share. Copied once into the **Sources** page on first start; after that pick shares, folders and Confluence there (docs/SOURCES.md) |
   | `MAMBA_SMTP_HOST`, `MAMBA_DIGEST_TIMES`, `MAMBA_DIGEST_TO`, `MAMBA_DIGEST_FROM` | Exchange relay and the digest email (optional) |
   | `MAMBA_CHANGE_WINDOWS`, `MAMBA_CAPACITY_LIMITS` | optional, for proactive insights |

3. **Denylist (recommended):** put the real names that must never leave the site (sites, fabrics, hostnames,
   tenants, internal domains), one regex per line, in `/opt/mamba-brain/denylist.txt`, and set
   `MAMBA_DENYLIST_HOST_FILE=./denylist.txt`. The contract report is withheld if it would carry one out.

You can check the network before starting anything: `/opt/mamba-brain/offline/preflight.sh`.

## 6. Second install run (preflight, start, checks)

```bash
./install.sh --dir /opt/mamba-brain
```

It runs the **preflight** (host, DNS, TCP and TLS to every system in `.env`, verified against `tls/ca.pem`;
on an upgrade the APIC and Avi rows follow the Sites page: a pinned site must present its pinned certificate,
and a site set to "off" is a warning, not a failure) and
refuses to start if anything fails. Fix what it reports and run it again (`--force` only if you accept a
failure, e.g. a system you'll connect later). Then it starts the stack with no build and no pulls and runs the
self-check and the contract test. Those fail on credentials at this point: that is expected, OpenBao is empty.

## 7. Load the credentials into OpenBao

From `/opt/mamba-brain`, one command per secret. `-` asks for the value without echoing it; `@file` reads a file:

```bash
cd /opt/mamba-brain
offline/bao-put.sh apic    username=mamba-ro cert_name=mamba private_key_pem=@/root/mamba-ro.key
#   or one per site if the APICs have different keys:  offline/bao-put.sh apic/DC2 username=... private_key_pem=@...
#   (or set each site's login later on the Sites page, step 9)
offline/bao-put.sh avi     username=mamba-ro password=-
offline/bao-put.sh grafana token=-                     # or, when Grafana can't mint a token: username=mamba-ro password=-
offline/bao-put.sh smb     username='CORP\svc-mamba-ro' password=-
offline/bao-put.sh llm     api_key=-              # LiteLLM key; with a login script instead: llm username=... password=-
offline/bao-put.sh ndo     username=mamba-ro api_key=-   # only with NDO
offline/bao-put.sh smtp    username=... password=-       # only if the relay needs a login
shred -u /root/mamba-ro.key                               # the key now lives only in OpenBao
```

YAML integrations and MCP servers you add later use `integrations/<name>` and `mcp/<name>` the same way.

**OpenBao keys:** `openbao-init` keeps the unseal key and root token in a private Docker volume so the stack
restarts unattended. Take a backup now (`offline/backup.sh`) and keep it admin-only: it holds them.

## 8. Verify

```bash
cd /opt/mamba-brain
docker compose ps                                                     # all Up / healthy
docker compose exec backend python -m app.selfcheck --ldap-user 'CORP\you'   # accounts read-only, LLM, bge-m3, AD
docker compose exec backend python -m app.contract                    # each integration answers; counts only
docker compose exec backend python -m app.retrieval --set pack        # knowledge pack search (after the first sync)
```

| Check | Pass when |
|---|---|
| self-check | every row OK: OpenBao write is denied, APIC roles are all `readPriv`, Avi has no `WRITE_ACCESS`, the Grafana login has no write, `llm` answers JSON and Hebrew, `embedder` is bge-m3, AD login maps you to `admin` |
| contract | every row PASS; empty-field warnings tell what a real system returns differently from the simulator |
| retrieval | pass count close to the CI result (pack: 51 of 55) |

The contract report holds only pass/fail, counts and timings, so it may be read out of the closed network. The
self-check names real systems in its details: keep it on-site. Nothing else (no answers, no fabric data) should leave.

**After every install or upgrade**, one command covers the self-check, the contract test, the Health page, the
scheduled jobs, permissions, the Networks page and forgotten folders, in one report that is safe to share:

```bash
docker compose exec backend python -m app.syscheck --ldap-user 'CORP\you'
```

[SYSTEM-CHECK.md](SYSTEM-CHECK.md) has a prompt that makes an AI assistant run it and explain the result, a prompt
for The Watcher, and a short click-through list.

## 9. First login

1. On your PC, trust the internal CA (if it isn't already) and open `https://<MAMBA_HOSTNAME>/`.
2. Log in with your AD account (`CORP\you` or `you`). Admins see the admin drawers and the **Access** page,
   where more AD group rules can be added (kept in the database; `.env` groups stay the starting point) and
   PC (MCP) tokens can be revoked.
3. Open **Sites** (admins): every APIC cluster and Avi controller, its TLS choice, where its login comes
   from, and a **Test** button (connect, TLS, sign in, one read-only GET; it shows only pass/fail and counts).
   For a self-signed certificate choose **Pin this server's certificate**, press **Fetch certificate**,
   compare the SHA-256 with the one in the APIC/Avi GUI, save, then Test. Add, rename, turn off or remove
   sites here when the APICs change; it applies within seconds, with no restart and no `.env` edit. A login
   typed here goes straight into OpenBao (`secret/mamba/sites/<id>`) and is never shown again.
4. Ask `What is the status of our ACI sites?`: the answer should cite one live inventory per site.
5. Open **Jobs**: the scheduler heartbeat is green and the pollers have run.
6. Open **Knowledge**: the SMB share and the knowledge pack are indexed (the first bge-m3 pass over the pack takes a while on CPU).

## 10. Teach it the site (no new import needed)

* On-prem data: copy configs, exports and documents into `/opt/mamba-brain/imports/`, label folders with
  `_mamba.yaml`, write `imports/glossary.yaml`, then
  `docker compose exec backend python -m app.ingest --check`. See [ONPREM-DATA.md](ONPREM-DATA.md).
* More systems: a YAML file in `integrations/` (REST) or `integrations/mcp/` (MCP), credentials with
  `offline/bao-put.sh integrations/<name> ...`, then reload. See `integrations/README.md`.
* Team skills: `skills/<name>/SKILL.md`.

## Backups

The `backup` service takes a backup every day at `MAMBA_BACKUP_TIME` (local time, default `03:30`) into
`backups/mamba-auto-<date>/` in the install folder, and keeps the newest `MAMBA_BACKUP_KEEP` (default 7).
It never stops Mamba: the database is saved as a dump, plus OpenBao, its unseal material, AppRole, the database
secret, `.env` and `tls/`. The Health page shows the last backup (OK, late after 36 h, or the error).
`MAMBA_BACKUP_TIME=off` turns it off. Backups you take by hand with `offline/backup.sh` (`backups/mamba-*`)
are never pruned.

Each backup holds the OpenBao unseal key and root token: the folders are admin-only. Copy them off the host
on a schedule (for example to the backup share), because a backup on the same disk does not survive a
lost disk. `offline/restore.sh backups/<dir>` restores either kind; for a scheduled one it loads the
database dump into a fresh database.

## Upgrades and recovery

Next release: `offline/backup.sh`, then the same steps 1 to 3 with the new bundle and
`./install.sh --dir /opt/mamba-brain` once. `.env`, `tls/`, `imports/`, the data and OpenBao are kept, and
`MAMBA_VERSION` is updated for you. To roll back: `offline/restore.sh backups/<dir>`.

The first start of a release with the Sites page copies the APIC and Avi sites from `.env` into it once
(with TLS "off" where `MAMBA_*_VERIFY_TLS=false`) and keeps using the logins already in OpenBao. After that,
change sites on the page; editing `MAMBA_APIC_SITES` in `.env` no longer changes anything. Any local edit to
`docker-compose.yml` (such as the TLS workaround lines) is replaced by the release's file, which now passes
these settings itself.

Chat says the AI API returned 403 `not_whitelisted`? The gateway allow-lists the calling application.
Ask its admins to allow Mamba, or set `MAMBA_LLM_USER_AGENT` (and `MAMBA_LLM_EXTRA_HEADERS`) to what it expects.

Sign-in says "Demo mode" or accepts password `mamba`? `.env` still has `MAMBA_DEMO_MODE=true`: set it to
`false` and run `docker compose up -d` (a restart doesn't reload `.env`). The preflight fails on it too.

If something is wrong: `docker compose logs backend worker`, `docker compose logs proxy` (TLS, 502s).

### After a host restart

From 0.3.2 nothing needs doing: every service has `restart: unless-stopped`, so Docker brings the stack back
when it starts, and `openbao-unseal` unseals the vault within seconds (it comes back sealed after every
restart). The **Health** page (the status light at the top right of every page) shows the vault state, the worker,
the search model and every source; check it after a reboot. Admins can also run the full self-check there
(the same checks as `python -m app.selfcheck`).

### Search model

The Health page says whether `bge-m3` actually loaded. If it could not (missing `./models/bge-m3`), search
falls back to a weak dev embedder and the page shows a FAIL: fix the model folder and run `docker compose up -d`.
Documents indexed by a different model are re-embedded automatically on the next documents sync (a few
thousand chunks per run), so switching models never leaves half the index unsearchable.

- **Windows + Docker Desktop:** Docker Desktop only starts when a user signs in. Turn on *Settings > General >
  Start Docker Desktop when you sign in to your computer*, and plan who signs in after a patch reboot (or run
  the host with automatic sign-in for a service account, if your policy allows it).
- `docker compose stop` (or `down`) is remembered: stopped services stay stopped after a reboot until
  `docker compose up -d`.
- `docker compose up -d` is still always safe to run. Never start the vault alone
  (`docker compose up -d --no-deps openbao`) and then stop `openbao-unseal`: the vault stays sealed and every
  secret read fails (the Health page says so).

### Windows hosts (Docker Desktop)

Run an elevated PowerShell. Docker Desktop must use Linux containers, and *Settings > General > Start Docker
Desktop when you sign in* must be on (see "After a host restart").

| Linux | Windows |
|---|---|
| `cat ...tar.part* \| tar -xf -` | `cmd /c "copy /b mamba-brain-X-offline.tar.part* bundle.tar"` then `tar -xf bundle.tar` (verify the parts first: `Get-FileHash` against `.parts.sha256`) |
| `./install.sh --dir /opt/mamba-brain` | `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dir C:\mamba-brain` (same steps and flags: `-Force`, `-Sim`, `-WithLlm`) |
| `offline/bao-put.sh avi username=mamba-ro password=-` | `.\offline\bao-put.ps1 avi username=mamba-ro password=-` (same arguments) |
| `offline/preflight.sh` | run by `install.ps1`, from inside Docker with the stack's own DNS settings, so it sees what Mamba sees |
| `docker compose ...` | the same, in `C:\mamba-brain` |

* `install.ps1` normalises `.env` if Notepad saved it with Windows line endings, and checks that ports 443/80 are
  free on Windows itself.
* **DNS:** if servers are known by a bare name (no dots) or names resolve only some of the time inside the
  containers, set `MAMBA_DNS_SEARCH=<your DNS domain>` and `MAMBA_DNS_NDOTS=2` in `.env` and run
  `docker compose up -d`. This replaces the hand-made `resolv.conf` and network aliases from the first install:
  delete those from `docker-compose.override.yml`.
* Backups: scheduled backups run inside the stack (see "Backups"), so no script is needed on the host. To
  restore on Windows, run `offline/restore.sh` from Git Bash or WSL in the install folder.
* Don't install through WSL on a folder under `/mnt/c`: it works, but file access there is very slow.

### Known on-prem situations (from the first install)

| What you see | Why, and what to do |
|---|---|
| Every AD sign-in fails; preflight says `LAB CA ONLY` | `install.sh` made throwaway lab certs because `tls/` was empty. Put the internal CA chain in `tls/ca.pem` (and a real `server.crt`/`key`), then `docker compose up -d`. Sign-in never sends a password over TLS it can't verify. |
| Teammates can't open `https://<MAMBA_HOSTNAME>/` | The name needs a DNS record (or a hosts entry on each PC) pointing at the Mamba host. Ask for it before the install day. |
| Teammate wants Mamba in Claude Code / Desktop (MCP) | After signing in, `POST /api/auth/mcp-token` (the PC token button) gives a 90-day bearer token. The MCP endpoint is `https://<MAMBA_HOSTNAME>/mcp/` with `Authorization: Bearer <token>`; `client-hooks/README.md` has the offline `mcp-remote` config. Admins revoke tokens on the Access page. |
| Give one person access, or an AD group whose exact name you don't know | Access page, "Give access to a group or a person": search by part of a name, user name or email (Hebrew works), select, choose a level. The search signs in to AD with the admin's own password each time. To skip that, store any ordinary read-only AD account: `offline/bao-put.sh ldap username=mamba-ro password=-`. |
| APIC self-check row stays WARN "own user object not visible" | The APIC user is restricted to a security domain, so APIC hides its own roles from it. Have an APIC admin confirm all its roles are read-only; then the WARN is expected. |
| Grafana row fails "store a token, or username and password" | Nothing stored in `secret/mamba/grafana`. Store a token, or `username=... password=-` if this Grafana can't mint one. Until then the Grafana poller skips quietly. |
| SMB share behind DFS: "No username or password was specified" | Fixed in the release after 0.3.1 (referral targets now get the same login). |
| A bare server name (no dots) resolves only sometimes inside containers (Docker Desktop) | Docker Desktop's resolver uses `ndots:0`. Use the full DNS name in `.env`, or mount a `resolv.conf` with your DNS domain in `search` and `options ndots:2` into `backend` and `worker`. If a host on your network has the same name as a stack service (`redis`, `postgres`, `openbao`, `frontend`) plus your DNS suffix, also add the alias `<service>.<your-domain>` to that service in `docker-compose.override.yml`. |
| AI API: `/models` works but chat gets 403 `not_whitelisted` | The gateway allow-lists callers per route. Its admins must issue a key for Mamba or allow it on the completions route; see above. |
