# Mamba Brain

An on-prem, **strictly read-only** AI teammate for **Mamba**, the Level 3 team that owns and runs the whole
environment. The assistant is **The Watcher**. It works like a senior L3 engineer: it checks every claim
against live systems and the team's documents, cites its evidence, pushes back when something doesn't add
up, and never changes anything.

This page explains how the project works. For the full detail on every setting, see
[docs/REFERENCE.md](docs/REFERENCE.md).

---

## 1. The idea in one picture

```
 Teammates (browser, Claude Code/Desktop via MCP)
        │  HTTPS (nginx, internal CA)
        ▼
 ┌─────────────┐   SSE live feed   ┌───────────────────────────── backend (FastAPI) ─────────────────────────────┐
 │  frontend   │ ◄──────────────── │  chat + The Watcher (LLM tool calling)   REST API   MCP server at /mcp/     │
 │  Next.js    │ ─── REST ───────► │  knowledge base (pgvector)  learning loop  audit log  integrations registry  │
 └─────────────┘                   └──────┬───────────────┬──────────────────────┬──────────────────────────────┘
                                          │ GET only      │ Redis (events,       │ Postgres (alerts, suggestions,
                                          ▼               │  Run-now queue,      │  chat, knowledge, jobs, metrics)
     ACI (many APICs) · NDO · Avi · Grafana ·             │  worker heartbeat)   │
     YAML integrations (F5, Palo Alto, NetBox, …)         ▼                      │
     SMB doc share (read)                         ┌──────────────┐               │
     on-prem LLM (LiteLLM: GLM, Qwen)             │    worker    │ ──────────────┘
     OpenBao (secrets, read-only AppRole)         │ (APScheduler)│  pollers, indexer, audit, insights, digest
                                                  └──────────────┘
```

Everything runs in Docker Compose on one host inside the closed network: `proxy`, `frontend`, `backend`,
`worker`, `postgres`, `redis`, `openbao` (+ `openbao-init`).

## 2. What The Watcher does

| Feature | What it means for the team | Where |
|---|---|---|
| **Chat (Hebrew/English)** | Ask anything. The model picks read-only tools itself, reads live state, then answers with a verdict and numbered citations (`[S1]` doc, `[L1]` live, `[C1]` challenge). | `engine/reasoning.py` |
| **Investigations** | Save a chat as an investigation: its questions, answers, files, pinned evidence, notes and conclusion stay together, everyone who can sign in can read it, and any engineer can carry on in it. Closing it can propose the conclusion as team knowledge ([docs/REFERENCE.md](docs/REFERENCE.md#investigations)). | `engine/cases.py`, `api/cases.py` |
| **Attachments** | Drop, paste or pick files in the chat: logs, `show tech`, packet captures, screenshots, PDF/Office files and archives of those. The Watcher searches the whole file and cites the line or packet. Secrets are blanked before it reads ([docs/REFERENCE.md](docs/REFERENCE.md#attachments)). | `engine/attachments.py`, `ingestion/attach_parse.py`, `ingestion/pcap.py` |
| **Critical panel** | ACI critical/major faults, Avi VS down/degraded, Grafana alerts. Verified on 2 polls, flapping suppressed, related alerts grouped into incidents. | `engine/critical_triage.py`, `correlate.py` |
| **Suggestions (nightly audit)** | Drift, expiring certs, 1-member pools, permit-any or orphan contracts, BD settings vs standard, undocumented objects. | `engine/nightly_audit.py` |
| **Proactive insights** | Notices without being asked: recurring alerts, rising trends, capacity running out, changes outside change windows. | `engine/insights.py` |
| **Seen this before** | Every real problem that cleared is remembered: how long it lasted, the APIC change made just before it cleared, and the fix the team wrote down. New alerts show the closest past incident and its fix in the Critical panel, and The Watcher asks this memory before recommending a fix. | `engine/history.py` |
| **Change review** | Paste a planned change (Changes button). The Watcher matches it to live objects (nodes, ports, EPGs, BDs, contracts, VMs, ESXi hosts, VSs, L3Outs, IPs) and checks what depends on them now: the other border leaf's BGP, single-homed hosts, running VMs, pool slack, open alerts, recent changes, rollback and change windows. Then it writes a review with pre-checks and questions. Read-only. Also a chat tool (`review_change`) and MCP tool. | `engine/change_review.py` |
| **Knowledge gaps** | When an answer is Unverifiable, says the evidence or docs are missing, or gets a thumbs down, the question is logged. Similar questions are grouped and ranked by how often they were asked (Knowledge drawer and the digest email). Anyone can teach the answer; an admin approves it like any learning, and the gap closes. The Watcher can list its own gaps (`knowledge_gaps`). | `engine/gaps.py` |
| **Runbook-guided investigations** | Follows the team's runbooks: runs the CHECK steps with read-only tools and returns CHANGE/ESCALATE steps to a person. | `engine/procedures.py` |
| **Knows its files** | Ask about a file by its name, or part of it, in Hebrew or English: The Watcher opens that file (`team_files`, `read_team_file`) instead of searching for whatever is near. It says so when a file is unreadable, empty or waiting for approval, and remembers which file a follow-up is about. The Brain page has "Ask about this file". | `engine/library.py` |
| **Awareness** | Every answer starts from what is going on: new and cleared alerts, files read this week, what the team taught it, open investigations. Records everyone signed in can see, never other people's private chats. | `engine/awareness.py` |
| **Knowledge base** | Indexes the SMB share (docx, pptx, vsdx, PDF via Docling, txt, Markdown) and the offline vendor knowledge pack ([Mamba-Knowledge](https://github.com/TeleportYT/Mamba-Knowledge), shipped in the bundle). Only changed files are re-indexed. Search is hybrid: meaning (bge-m3 vectors) plus exact keywords (Postgres full-text), so a fault code or CLI string is found even when the embedding blurs it. Each pack chunk keeps its product, version and heading. On-prem data (configs, CSV/Excel/JSON/YAML exports, logs) goes in the import folder, labelled per folder with tenant/environment/network/application, with a site glossary of what the names mean; secrets are blanked first ([docs/ONPREM-DATA.md](docs/ONPREM-DATA.md)). | `ingestion/` |
| **Trust in learned knowledge** | Every learned item says how sure the team is (verified, observed, hypothesis), what it applies to (site, product and version) and when it was last confirmed. Items not confirmed for `MAMBA_KNOWLEDGE_STALE_DAYS` (180) are flagged "to re-check" in Learned and in the digest, never deleted; an admin marks them still true. The Watcher sees all of it in its evidence. | `engine/learning.py` |
| **Docs for the release we run** | The Watcher reads the live APIC, Avi and vCenter versions (read-only, cached 30 min, refreshed in the background). When results hold docs for several releases of a product, the live release comes first, every doc says "matches live" or "live APIC runs 6.0", and a "Live software versions" evidence line is added. Uses the pack's `product_id`/`versions` when present, else parses `version`. | `engine/versions.py` |
| **Postmortem drafts** | "Write a postmortem for incident #12" (or `POST /api/history/{id}/postmortem`): a blameless draft from recorded facts only (timeline, APIC changes in the 2 h before it started, overlapping incidents, repeats and their fixes, the runbook), root cause marked "(hypothesis)" unless the team's note confirms it. Staged as a pending lesson for an admin to edit and approve. `GET /api/history/{id}/related` (MCP `get_incident_related`) links an incident to its postmortem, runbooks, similar incidents and changes. | `engine/postmortem.py` |
| **Network map** | Networks page: the sites, networks, VRFs and subnets The Watcher believes exist, from APIC and the learned documents, with the reason for each. Admins confirm, move, rename, merge, reclassify or rule them out, one by one or many at once. The team's word always wins over later looks, and answers use it ([docs/REFERENCE.md](docs/REFERENCE.md#network-map)). | `engine/topology.py`, `api/topology.py` |
| **Sanitized TAC reports** | TAC reports page: turn pasted text, an answer, an alert, a past incident or the environment state into a report for vendor support (optionally written up as a TAC case). Every real name, address and secret is replaced by a consistent placeholder (ORION -> TENANT-1 everywhere, 10.20.30.41 -> 198.18.0.41 keeping subnets), shown side by side for review, leak-checked, and exported only after an engineer approves it. TAC's reply can be read back with the real names. Rules are config: sanitize.yaml, the glossary, the denylist, the Sites page ([docs/TAC-REPORTS.md](docs/TAC-REPORTS.md)). | `engine/sanitize.py`, `api/tac_reports.py` |
| **Learning loop** | Teach it facts and procedures, correct answers (thumbs down + correction). Everything waits for admin approval before it becomes knowledge. | `engine/learning.py`, `api/feedback.py` |
| **Environment digest** | A Hebrew status email at set times, sent through the on-prem Exchange relay. | `engine/digest.py` |
| **Tasks** | Assign an investigation to The Watcher (runs now, read-only) or to a teammate. | `api/routes.py` |
| **MCP** | Teammates' Claude Code/Desktop can ask The Watcher and read the same tools (`ask_the_watcher`, `get_aci_*`, …). | `mcp/server.py` |
| **Brain page** | A live map of indexes, senses (integrations), learned knowledge and vital signs. | `frontend/src/app/brain` |

## 3. How a question is answered

1. **Plan.** The model gets the question, a short history (hard size cap) and the list of tools for this
   deployment: core tools, built-in integrations that are on, and every YAML integration.
2. **Observe.** It calls tools in parallel (one round, usually). Each tool does bounded GETs (per-APIC
   concurrency gate, shared 20 s cache, result caps), so big fabrics don't flood the prompt or the APICs.
3. **Challenge.** Deterministic checks add warnings: no rollback, no redundancy, asymmetric paths, docs that
   disagree with live state.
4. **Answer.** Only from the numbered evidence. If a system isn't connected, it says so and does not guess.
5. **Record.** The answer is saved (so it can be rated), plus timing and usage metrics, all kept locally.

If the LLM endpoint rejects tool calling, a keyword "guided" pipeline takes over (`MAMBA_LLM_TOOLS=off` forces it).

## 4. Read-only by design (five layers)

1. Connectors only have `get_json()` / `get_paged()` (`connectors/readonly.py`).
2. A transport guard refuses any non-GET before a socket opens.
3. No login POSTs: APIC uses X.509 signed GETs, Avi uses Basic auth on each GET, Grafana uses a Viewer token.
4. A static test fails the build if any connector code could write.
5. The service accounts are read-only on the devices too.

The only writes go to Mamba Brain's **own** database. Every action is in the audit log.

## 5. Integrations: technology-agnostic

* **Built-in:** ACI (many APIC clusters) and Avi (many controllers), managed by admins on the **Sites** page with TLS per site (CA, pinned certificate or off), NDO, Grafana, and **VMware vCenter through
  the ACI VMM integration**. That last one is read via APIC, with no vCenter account and no login POST. It
  covers VM to EPG/port group to ESXi host to leaf, and flags VMM problems: a host with no LLDP/CDP leaf
  neighbour, an EPG with no port group, a VM with no leaf path, or vCenter offline.
* **Fabric edge (any vendor):** L3Outs (VRF, border-leaf paths), live BGP peer state, L4-L7 devices, service
  graphs and PBR destinations, read from APIC (tool `aci_fabric_edge`). The Palo Alto template adds the
  firewall's side of the same links: interfaces, zones, and BGP peers to the border leaves. Turn any off with
  `MAMBA_INTEGRATIONS_DISABLED`.
* **Config-only:** drop a YAML file in `./integrations/` and reload. Each endpoint becomes a tool named
  `x_<name>_<endpoint>`. Credentials go in OpenBao at `secret/mamba/integrations/<name>`. Templates ship for
  NetBox, F5, Palo Alto, FortiGate, Infoblox, ISE, Prometheus, ServiceNow and Kubernetes
  (`backend/app/integrations/templates`). See [integrations/README.md](integrations/README.md).
* A system that needs POST to read (vCenter sessions, Check Point, Elasticsearch search) needs a small code
  connector. Config alone can't do it.
* **MCP servers:** one YAML file per server in `./integrations/mcp/` (stdio command in the backend container,
  or a Streamable HTTP URL on-prem). Only tools named in `allow` are offered, as `m_<name>_<tool>`, and a tool
  is refused if its name has a write verb or the server marks it destructive/not read-only. MCP has no
  GET/POST split, so the allowlist is the guarantee: allow only tools that read. See
  [integrations/mcp/README.md](integrations/mcp/README.md).
* **Skills:** `<name>/SKILL.md` instruction packs (Claude skill format) in `./skills/` or the knowledge pack's
  `skills/`. The prompt lists names and descriptions; `use_skill` reads one when it fits. Skills are followed
  with read-only tools and nothing a skill ships is ever run. See [skills/README.md](skills/README.md).

## 6. Scheduled jobs (worker)

The `worker` container runs APScheduler. The **Jobs** panel shows each job's schedule, last result and next run.
It also shows a live **scheduler heartbeat**: if the worker container is down, the panel says so in red.

| Job | Default schedule |
|---|---|
| `aci_critical`, `avi_critical`, `grafana_critical` | every `MAMBA_CRITICAL_POLL_SECONDS` (120 s) |
| `smb_index` | every `MAMBA_SMB_INDEX_MINUTES` (15) |
| `nightly_audit` | `MAMBA_NIGHTLY_AUDIT_CRON` (02:00) |
| `proactive_insights` | every `MAMBA_INSIGHTS_MINUTES` (60) |
| `network_map` | every `MAMBA_NETWORK_MAP_MINUTES` (60) |
| `environment_digest` | only when `MAMBA_DIGEST_TIMES` is set |

**Team schedules (from the UI, no rebuild).** In the Jobs panel, admins create, edit, pause, run and delete
schedules while the system runs. The worker applies changes within seconds.
* *Watcher checks:* a question The Watcher answers read-only on a schedule (every N minutes, daily at a time,
  or cron). Results are kept for the last 30 runs. A check that needs attention is marked red, and can email
  the team (every run, or only on attention) through the Exchange relay.
* *Built-in job schedules:* give any built-in job a new schedule. Pause or delete it to restore the default.
* Limits: checks run at most every `MAMBA_SCHEDULE_MIN_MINUTES` (15), and there are at most `MAMBA_SCHEDULE_MAX`
  (50) schedules. API: `/api/schedules`.

**Run now** (admins) is queued to the worker through Redis. If no worker is alive, the API runs the job itself.
If jobs look idle: `docker compose ps worker` and `docker compose logs worker`.

**Run history.** Every run of a job or team check is kept (last `MAMBA_JOB_KEEP_RUNS`=50 per job) with its time,
duration, status, trigger (schedule, team schedule, Run now, worker start), the steps it performed and what it found
(severity, object, site, evidence, link to the alert or suggestion). Open "Runs" on a job in the Jobs panel.
API: `GET /api/job-runs?job=<id>` and `GET /api/job-runs/{id}` (team checks are `check:<schedule id>`).

## 7. Configuration and secrets

* `.env` holds **settings only** (URLs, schedules, limits): copy `.env.example`. Anything that may differ
  on-prem is a setting, not code, so it can be adjusted without a new import.
* **Credentials never go in `.env`.** They live in OpenBao (`secret/mamba/...`), read with a read-only
  AppRole. Backups hold the unseal key: keep them admin-only.
* LLM: `MAMBA_LLM_BASE_URL` (the on-prem LiteLLM), `MAMBA_LLM_MODEL` (GLM alias, chat + tools),
  `MAMBA_LLM_FAST_MODEL` (Qwen alias, background work).
* Login: AD over LDAPS (`Mamba-Admins`, `Mamba-Engineers`). Demo mode: any user, password `mamba`,
  `admin*` users are admins.

## 8. Two environments, one bundle

| | Dev PC (internet) | On-prem (air-gapped) |
|---|---|---|
| Data | fixtures (`MAMBA_DEMO_MODE=true`) or the HTTPS simulator | the real systems |
| LLM | NVIDIA hosted GLM (`.env.dev`, git-ignored) | on-prem LiteLLM |
| Install | `docker compose up --build` | `offline/install.sh` from the bundle |

**No fabric data ever leaves on-prem**, not even sanitised. The simulator's data is hand-written. On-prem
checks print only pass/fail, counts and timings.

**Release flow (few imports):** build and test everything outside, then push a `v*` tag. CI runs the full
e2e gate and builds the amd64 offline bundle (images, models, preflight, contract test) as GitHub Release parts.
The bundle also carries the knowledge pack (Mamba-Knowledge at `MAMBA_KNOWLEDGE_REF`, checksums verified).
The repo is private, so the bundle workflow needs a read-only token for it in the secret `KNOWLEDGE_PACK_TOKEN`;
without it the bundle is built without the pack and the run shows a warning.
Import that one bundle and follow **[docs/ONPREM-INSTALL.md](docs/ONPREM-INSTALL.md)** (step by step: download,
import, install, configure, credentials, verify, first login). The checks it runs on-prem:

```bash
offline/preflight.sh                              # DNS/TCP/TLS to every system
docker compose exec backend python -m app.selfcheck   # accounts really are read-only
docker compose exec backend python -m app.contract    # each integration answers; counts only
docker compose exec backend python -m app.syscheck    # all of it in one report that is safe to share (docs/SYSTEM-CHECK.md)
```

Upgrades: `offline/install.sh` in upgrade mode, with `offline/backup.sh` / `restore.sh`.

## 9. Develop and test

```bash
# dev stack on the Mac
docker compose --env-file .env.dev up --build -d
# + simulator (two APIC sites, Avi, Grafana, integration templates on :8447)
docker compose -f docker-compose.yml -f docker-compose.sim.yml up -d

# backend
cd backend && uv venv -p 3.12 && uv pip install -e '.[dev]'
.venv/bin/pytest -q && .venv/bin/ruff check app tests
# frontend
cd frontend && npm install && npm run dev
```

**CI** (every push): backend tests and lint, frontend build, AD login against a Samba DC, Docling with real
models, and `ci/e2e.sh`. That last one runs the whole stack against the simulator and checks the self-check,
chat, worker jobs, the contract test, preflight, and that the simulator saw zero writes.

**Leak check** (`python -m app.leakcheck`): secrets (keys, tokens, quoted passwords) in any tracked file, and,
with `MAMBA_DENYLIST_FILE`, the real names from your private denylist (one regex per line; kept on your PC,
on-prem, or in the `MAMBA_DENYLIST` CI secret, never in git). Hits show file:line and the entry number only.
It runs in CI, as a pre-commit hook (`git config core.hooksPath ci/hooks`), and on-prem on the contract report,
which is withheld if it would carry a denylisted name out.

**Retrieval checks** (no model; safe on-prem, prints only pass/fail and file names): golden queries that must
keep finding the right document. `evals/retrieval/demo.json` runs in CI (pytest and e2e on Postgres);
`pack.json` covers the knowledge pack and runs where the pack is indexed.

```bash
python -m app.retrieval                 # demo set
python -m app.retrieval --set pack      # Mamba-Knowledge pack (Mac rehearsal or on-prem)
```

**Evals** (real model, demo or simulator only, because they print answers):

```bash
python -m app.evals                 # dev set
python -m app.evals --set heldout   # before a release; never tune on it
python -m app.evals --set l3        # 23 L3 questions across technologies, scored per area
python -m app.evals --set features  # knowledge pack, version-matched docs, postmortems, gaps, learning
                                    # (set MAMBA_KNOWLEDGE_PACK_DIR to a Mamba-Knowledge checkout)
```

In demo mode each run first indexes the sample docs (and the pack, if set) and seeds the demo alerts, incident
history and knowledge gaps, the way the worker does at startup, so a fresh database gives the same answers as
the running stack (`--no-warm` skips it).

## 10. Code map

```
backend/app/
  api/          REST routes, feedback, Brain map
  connectors/   read-only clients: ACI, NDO, Avi, Grafana (+ demo fixtures)
  integrations/ registry, YAML REST integrations, templates, external MCP servers
  skills.py     SKILL.md instruction packs (use_skill)
  engine/       reasoning (The Watcher), triage, correlation, audit, insights, procedures, learning, digest
  ingestion/    SMB indexer and parsers, packet captures and attached files
  mcp/          MCP server for teammates' PCs (The Watcher as a tool)
  sim/          HTTPS simulator (synthetic data only)
  jobs.py, worker.py   scheduled jobs
  selfcheck.py, contract.py, evals.py, metrics.py, llmprobe.py
frontend/src/   Next.js UI (main page, Investigations, Brain page, drawers)
offline/        bundle build, install, preflight, backup/restore
ci/             e2e gate, Samba AD test
```

## 11. Status

**Built:** everything in sections 2 to 9. That includes multi-site ACI, NDO, Avi and Grafana, 9 integration
templates, agent-mode chat with citations, critical triage and incidents, nightly audit, proactive insights,
runbooks, seen-before incident memory, change review, knowledge gaps, the learning loop with feedback, the digest email, MCP (server and client), skills, the Brain page, metrics, AD login, OpenBao,
the offline bundle (dry run green), preflight, self-check, contract test, backup/upgrade and three eval sets.

**Left:**
* **First on-prem run.** Real GLM/Qwen tool calling through LiteLLM, real APIC/NDO/Avi/Grafana/AD, and the
  bge-m3 embedder on the target host are all unproven until then.
* **On-prem details still needed:** host specs, service accounts, LiteLLM URL and aliases, SMTP relay
  host/sender/recipients, SMB share path.
* **First real release:** push a `v*` tag and import.
* OpenBao listener TLS, and per-AD-group scoping of what each group may query.
* Ongoing UI polish.
