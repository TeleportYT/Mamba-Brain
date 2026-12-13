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

## 0. Model speed (if answers are slow or time out)

```bash
KEY=$(grep '^MAMBA_LLM_API_KEY=' .env.dev | cut -d= -f2-)
for effort in low max; do
  curl -s -o /dev/null -w "effort=$effort  first byte %{time_starttransfer}s  total %{time_total}s\n" \
    https://integrate.api.nvidia.com/v1/chat/completions -H "Authorization: Bearer $KEY" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"z-ai/glm-5.3-flash\",\"max_tokens\":200,\"reasoning_effort\":\"$effort\",\"messages\":[{\"role\":\"user\",\"content\":\"Hi\"}]}"
done
```

Mamba uses `low`, set by `MAMBA_LLM_REASONING_EFFORT`. If the first byte takes more than about 60s even at `low`, the free endpoint is queueing you. That is NVIDIA's queue, not Mamba, and the on-prem AI API won't have it.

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

0. `Hi` should answer in a few seconds with no citations, because greetings skip all checks.
1. `What is the status of our ACI sites?` should cite one fabric inventory per site (DC1 and DC2, each its own APIC cluster) `[L#]`. It should push back on the inactive leaf in DC1, the mixed firmware, and the two sites running different releases `[C#]`.
1b. `what sites we have? and what EPGs we have?` should list tenants, application profiles, EPGs and BDs per site, in addition to the site inventories.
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

**The knowledge pack.** Point the stack at your Mamba-Knowledge clone, sync, then run the golden queries:

```bash
echo 'MAMBA_KNOWLEDGE_PACK_HOST_DIR=/Volumes/Vivi ssd/Mamba-Knowledge' >> .env.dev
docker compose --env-file .env.dev up -d
docker compose exec backend python -m app.retrieval --set pack   # after the sync finished
```

Expect 24/24. With the hash embedder this mostly tests the keyword half; section 11 (bge-m3) tests both halves.
Then ask something only the pack answers, e.g. "what does fault F199144 mean?".

## 8. Memory approvals and watchers

- **Pending PC Memory Approvals**: approve one and reject one. The approved one is used in later answers.
- **Watcher Schedule**: click "Run now" on the nightly audit and watch the worker log and the Suggestions panel refresh.

## 9. Simulator: real connectors, TLS and read-only proof

This exercises the same code that will talk to the real APIC, Avi and Grafana: signed APIC requests, Avi Basic auth with paging, and a Grafana token over TLS.

```bash
docker compose --env-file .env.dev -f docker-compose.yml -f docker-compose.sim.yml up -d
docker compose --env-file .env.dev -f docker-compose.yml -f docker-compose.sim.yml exec backend python -m app.selfcheck
curl -sk https://localhost:8443/sim/stats   # APIC DC1: writes must be 0
curl -sk https://localhost:8446/sim/stats   # APIC DC2
curl -sk https://localhost:8444/sim/stats   # Avi
curl -sk https://localhost:8445/sim/stats   # Grafana
```

Pass when the self-check passes for `apic:DC1`, `apic:DC2`, avi and grafana (each account proven read-only) and no `/sim/stats` shows any `writes`.
Ask `What is the status of our ACI sites?` again. The evidence now comes through the real connector path, with one inventory per site, faults labelled `[DC1]`/`[DC2]`, and the pushback "ACI sites run different releases".
Go back to demo mode with `docker compose --env-file .env.dev up -d`, without the sim file.

## 10. MCP from Claude Code

1. In the UI, open **Connect PC** and click Generate token.
2. On the Mac:

```bash
export NODE_EXTRA_CA_CERTS="$PWD/tls/ca.pem"
claude mcp add --transport http mamba https://localhost/mcp/ --header "Authorization: Bearer <token>"
claude   # then: "use mamba to list ACI fabric nodes"
```

Pass when `list_aci_sites`, `get_aci_fabric_inventory` and the other tools appear and return data. Try "use mamba to compare software versions between our ACI sites".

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
