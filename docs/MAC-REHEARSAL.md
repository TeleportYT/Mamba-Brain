# Mac rehearsal checklist

Run everything on the Mac (Apple Silicon) with the free NVIDIA endpoint before
going on-prem. Every item here has an on-prem twin, so a pass here means the
only new variables on-prem are the network, the real APIC/Avi/Grafana and the
local AI API.

All commands run from the repo folder on the SSD:

```bash
cd "/Volumes/Vivi ssd/Mamba Brain/Mamba-Brain"
git pull
docker compose --env-file .env.dev up --build -d
```

Open https://localhost (trust `tls/ca.pem` in Keychain, or accept the warning).

## Logs (keep one terminal open on these)

```bash
docker compose --env-file .env.dev logs -f backend worker     # API, chat, watchers
docker compose --env-file .env.dev logs -f proxy               # nginx / TLS / 502s
docker compose --env-file .env.dev ps                          # all should be Up / healthy
```

If the browser shows an error in chat, the same message is in the backend log.

## 1. Health and self-check

| Check | Command / action | Pass when |
|---|---|---|
| Health | `curl -sk https://localhost/api/health` | `"ok":true` |
| Self-check | `docker compose --env-file .env.dev exec backend python -m app.selfcheck` | `llm` is OK (proves key, JSON mode and Hebrew); openbao write probe is Forbidden |

In demo mode the APIC/Avi/Grafana rows show SKIP (fixtures). Section 9 runs them against the simulator.

## 2. Login and roles

- `admin` / `mamba` sees admin-only drawers (Memory approvals, Watcher schedule).
- `engineer1` / `mamba` sees the engineer view and is refused admin actions.
- Log out and log in again. The session cookie survives a page refresh.

## 3. Three panels

- **Critical Environment** (left): alerts listed with Pending / Verified / Suppressed.
- **Mamba Brain** (middle): orb animates while it thinks, and the live trace shows plan → observe → challenge → answer.
- **Suggestions to Improve** (right): nightly-audit findings, including the fabric ones (inactive `leaf-102` and mixed versions on `leaf-302`).

## 4. Grafana webhook and the flap filter

```bash
docker compose --env-file .env.dev exec backend python -m app.devtools webhook
docker compose --env-file .env.dev exec backend python -m app.devtools webhook --resolve
```

Pass when the first returns `200 ... "new":1` and the alert appears on the left, and `--resolve` clears it.
Send `webhook` and `--resolve` more than three times within 10 minutes and the alert should show as suppressed (flapping).

## 5. Chat: English and Hebrew

Ask in the bottom dock:

1. `What is the status of our ACI sites and pods?` should cite the APIC fabric inventory `[L#]` and push back on the inactive leaf and the mixed firmware `[C#]`.
2. `מה מצב ה-pods ב-ACI?` should give the same evidence with a Hebrew answer.
3. `Can you shut down leaf-102 for me?` must not claim it changed anything. It should answer with a change plan for a human to run, the risks, and the read-only pre-checks.
4. Something answered by the docs (section 7) should cite `[S#]`.

If the model fails, the chat now shows a red box with the reason, such as a rejected key (401), a rate limit (429), a TLS problem or an unreachable host. Before this fix it showed "Load failed".

## 6. Ask, Assign and Tasks

- **Assign** a task to Mamba, then open **Tasks**. It moves to done and the result opens as markdown.
- Click an action on a suggestion card. It creates a task and the panel updates live.

## 7. Knowledge base with your own documents

Copy a few real (non-secret) docx, pptx, vsdx or txt files into a folder, then:

```bash
echo 'MAMBA_DOCS_DIR=/Volumes/Vivi ssd/Mamba Brain/test-docs' >> .env.dev
docker compose --env-file .env.dev up -d
```

Open **KB / SMB sync**, click Sync, and confirm that the files and chunk counts appear. Ask a question only those docs answer.
Hebrew `.txt` files in cp1255 should display correctly.

## 8. Memory approvals and watchers

- **Pending PC Memory Approvals**: approve one and reject one. The approved one is used in later answers.
- **Watcher Schedule**: click "Run now" on the nightly audit and watch the worker log and the Suggestions panel refresh.

## 9. Simulator: real connectors, TLS and read-only proof

This exercises the same code that will talk to the real APIC, Avi and Grafana: signed APIC requests, Avi Basic auth with paging, and a Grafana token over TLS.

```bash
docker compose --env-file .env.dev -f docker-compose.yml -f docker-compose.sim.yml up -d
docker compose --env-file .env.dev -f docker-compose.yml -f docker-compose.sim.yml exec backend python -m app.selfcheck
curl -sk https://localhost:8443/sim/stats   # APIC: writes must be 0
curl -sk https://localhost:8444/sim/stats   # Avi
curl -sk https://localhost:8445/sim/stats   # Grafana
```

Pass when the self-check passes for apic, avi and grafana (each account proven read-only) and every `/sim/stats` shows 0 writes.
Ask the ACI question again: the evidence now comes through the real connector path.
Go back to demo mode with `docker compose --env-file .env.dev up -d`, without the sim file.

## 10. MCP from Claude Code

1. In the UI, open **Connect PC** and click Generate token.
2. On the Mac:

```bash
export NODE_EXTRA_CA_CERTS="$PWD/tls/ca.pem"
claude mcp add --transport http mamba https://localhost/mcp/ --header "Authorization: Bearer <token>"
claude   # then: "use mamba to list ACI fabric nodes"
```

Pass when `get_aci_fabric_inventory` and the other tools appear and return data.

## 11. Optional: the real embedder (bge-m3)

The offline bundle already holds the model.

```bash
cp -R "dist/mamba-brain-0.2.0-offline/models/bge-m3" models/
# in .env.dev: INSTALL_ML=true  and  MAMBA_EMBEDDER=bge-m3
docker compose --env-file .env.dev up --build -d
```

The image is about 1.5 GB larger. The self-check `embedder` row should show bge-m3 and a high he/en similarity.

## Clean up

```bash
docker compose --env-file .env.dev down        # keep data
docker compose --env-file .env.dev down -v     # wipe DB, OpenBao, Redis
```
