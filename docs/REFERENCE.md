# Mamba Brain: full reference

The detailed reference for every feature and setting. Start with the short guide in [../README.md](../README.md).


On-prem, **strictly read-only** AI teammate for **Mamba**, the Level 3 team that owns and runs the whole
environment. The assistant is called **The Watcher**: a senior L3 engineer that reasons across networking, load
balancing, compute, security and observability, verifies every premise against the team's documents and live
state, and pushes back like a senior peer instead of agreeing. It is not tied to one vendor: today it reads
Cisco ACI (many APIC sites), Cisco NDO, VMware Avi (NSX ALB) and Grafana, and new systems are added as
integrations.

```
┌──────────────── Critical Environment ─┬──── Mamba Brain (status, trace) ────┬── Suggestions to Improve ──┐
│ verified ACI crit/maj faults,         │ watcher jobs · PC MCP clients ·     │ 02:00 audit: drift, certs, │
│ Avi VS down/degraded, Grafana alerts  │ indexed docs · live reasoning trace │ 1-member pools, contracts, │
│ (flaps filtered)                      │                                     │ missing docs               │
├───────────────────────────────────────┴──── Chat, Ask, and Assign Tasks (he/en) ─────────────────────────────┤
```

## Two environments

Development happens on an **internet-connected PC** with no access to the data center. Production is
**air-gapped**. The repo is built around that:

| | Connected dev PC | Air-gapped on-prem |
|---|---|---|
| Controllers | in-process fixtures (`MAMBA_DEMO_MODE=true`) or the **HTTP simulator** | real APIC / Avi / Grafana |
| LLM | NVIDIA hosted trial of the same model (`.env.dev`) | your existing on-prem AI API |
| Images | built here (`offline/build-bundle.sh`) | `docker load` from the bundle, `--no-build --pull never` |
| Models | downloaded once into the bundle | read from `./models`, `HF_HUB_OFFLINE=1` |
| Validation | `pytest`, simulator stack | `python -m app.selfcheck` |

### Quick start on the dev PC

```bash
offline/make-lab-certs.sh mamba.lab          # throwaway CA + cert for the TLS proxy
INSTALL_ML=false docker compose up --build    # demo mode, fixtures, no GPU, no model download
# https://mamba.lab  (add "127.0.0.1 mamba.lab" to /etc/hosts, trust tls/ca.pem)
```

Demo login: any username, password `mamba`; usernames starting with `admin` get the admin role.

**Simulator** (real connectors, real auth, TLS, pagination, write tripwire):

```bash
docker compose -f docker-compose.yml -f docker-compose.sim.yml up -d
docker compose -f docker-compose.yml -f docker-compose.sim.yml exec backend python -m app.selfcheck
curl --cacert tls/ca.pem https://localhost:8443/sim/stats     # "writes" must never appear
```

The simulator (`backend/app/sim`) serves two ACI sites, APIC DC1 (`:8443`) and APIC DC2 (`:8446`), plus Avi
(`:8444`) and Grafana (`:8445`), using the
documented response shapes (APIC `imdata`/`totalCount` MOs, Avi inventory with absolute `next` paging,
Grafana Alertmanager v2). It verifies APIC X.509 request signatures, Avi Basic auth + `X-Avi-Version`, and
the Grafana bearer token, and refuses and counts any non-GET.

**Real LLM from the dev PC:** copy `.env.dev.example` to `.env.dev` (git-ignored), put your
build.nvidia.com key in it, then `set -a; . ./.env.dev; set +a` before starting the backend. It calls
`z-ai/glm-5.3-flash`, the same model your on-prem AI API serves, so prompts and Hebrew behaviour carry over.

## Installing on the air-gapped site

The ordered runbook is [ONPREM-INSTALL.md](ONPREM-INSTALL.md). In short:

1. **Get the bundle.** Push a release tag (`v0.3.0`). CI builds it on amd64 after the full simulated test
   passes, and attaches it to the GitHub Release (see *Releases for the closed network* below). You can also run
   `offline/build-bundle.sh` yourself. The bundle holds every image, `models/bge-m3`, `mcp-remote`, the source,
   `install.sh`, `preflight.sh` and `SHA256SUMS`.
2. Carry it over. That is one import per release.
3. **On-prem, first run:** `./install.sh --dir /opt/mamba-brain`. It verifies checksums and the CPU
   architecture, loads the images, creates `/opt/mamba-brain/.env`, and stops.
4. Fill in `.env`: `MAMBA_DEMO_MODE=false`, `MAMBA_APIC_SITES`, Avi, Grafana, the AI API, LDAP and SMB. Put your
   internal CA chain in `tls/ca.pem` and the proxy cert in `tls/server.crt|key`, and load the credentials (below).
5. **Run `./install.sh` again.** It runs the **preflight** first and refuses to start if anything fails
   (`--force` overrides). The preflight checks:
   - the host: CPU, RAM, disk, Docker, ports, SELinux and the clock
   - DNS, TCP and TLS to every system, verified against `tls/ca.pem`

   It then starts the stack and runs the **self-check** and the **contract test**. The contract test runs
   every read The Watcher relies on against the real APIC sites, Avi, Grafana and the AI API. It reports only
   pass/fail, counts, timings and the names of fields that came back empty, so the report holds no fabric
   data and you can read it out of the closed network. Reports are written to `selfcheck.json` and
   `contract.json`.

You can run the preflight on its own before anything is installed: `./preflight.sh --env my.env --ca ca.pem`.
Re-run the checks any time:

```bash
docker compose exec backend python -m app.selfcheck --ldap-user 'CORP\you' --json /tmp/report.json
docker compose exec backend python -m app.contract
```

### What the self-check proves (without changing anything)

| Check | How |
|---|---|
| OpenBao | AppRole login works, every secret is readable, **a write attempt is denied** |
| Postgres / Redis | reachable, pgvector extension present |
| Embedder | bge-m3 loads **offline**; a Hebrew and an English sentence that mean the same thing score closer than an unrelated one |
| Docling | its models load **offline** and a sample PDF comes back with its table intact (WARN if not installed: plain PDF text is used) |
| LLM | the configured model is listed by `/models`, answers, returns valid JSON, replies in Hebrew |
| APIC | cert-signed GET works; reads its own `aaaUserRole`s and **fails if any is not `readPriv`** |
| Avi | paged VS read works; reads its own role and **fails on any `WRITE_ACCESS`** |
| Grafana | alerts readable; **fails if the token has write/create/delete/admin permissions** |
| SMB | lists the share and reads one file (`rb`) |
| AD | LDAPS handshake with the internal CA; optional real login + group mapping |
| `--check-egress` | optional: confirms the host has no internet |

## Internet-dependency audit (v0.1 → v0.2)

| Found in v0.1 | Fix |
|---|---|
| `SentenceTransformer("BAAI/bge-m3")` downloaded from Hugging Face on first use | loads only from `MAMBA_EMBEDDER_PATH` with `local_files_only`, and `HF_HUB_OFFLINE=1` is forced |
| `docker compose up --build` on-prem would hit PyPI, npm, PyTorch and Docker Hub | images are prebuilt and shipped; install uses `--no-build --pull never` |
| Claude Desktop config used `npx -y mcp-remote`, which fetches from npm | `mcp-remote` tarball ships in the bundle (`client-hooks/README.md`) |
| TLS to internal controllers relied on public CAs | `MAMBA_CA_BUNDLE` (`tls/ca.pem`) is used for APIC, Avi, Grafana, LDAPS and the LLM |
| Library telemetry and update checks | `FASTMCP_CHECK_FOR_UPDATES=off`, `HF_HUB_DISABLE_TELEMETRY`, `DO_NOT_TRACK`, `OTEL_SDK_DISABLED`, Next.js telemetry off |

`tests/test_offline.py` blocks every non-loopback socket and DNS lookup, then runs indexing, the audit,
the reasoning engine, chat and MCP, and fails on any outbound attempt. The UI loads nothing external: there
are no web fonts or CDNs, and the proxy sends a `default-src 'self'` CSP.

## TLS

`proxy` (nginx) terminates TLS for the UI, API, SSE and MCP on 443 and redirects 80. Only the proxy publishes
ports; OpenBao listens on host loopback for admin use. See `tls/README.md`. Teammates' PCs must trust the CA
that signed `server.crt`.

## Stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 15 (App Router, TS), Tailwind v4, shadcn/ui-style components (Radix) |
| API | Python 3.12, FastAPI, SSE live feed, FastMCP (Streamable HTTP) at `/mcp/` |
| Data | PostgreSQL 16 + pgvector (HNSW cosine), Redis (pub/sub + job commands) |
| Scheduler | APScheduler in a separate `worker` container |
| Embeddings | `BAAI/bge-m3`, local, 1024-d |
| LLM | your on-prem OpenAI-compatible AI API, default model `z-ai/glm-5.3-flash` |
| Parsers | Docling for PDFs (layout, tables, headings; offline models), pypdfium2 fallback, python-docx, python-pptx, lxml Visio parser (shapes + connector graph), charset-normalizer (UTF-8/cp1255) |
| Auth | AD via ldap3 (LDAPS bind, nested-group check for `Mamba-Admins` / `Mamba-Engineers`, plus groups and single users added on the Access page), JWT sessions |
| Secrets | OpenBao, AppRole, read-only policy. No credentials in `.env` |
| Edge | nginx TLS proxy |

**LLM notes.** Any OpenAI-compatible server works. Set `MAMBA_LLM_BASE_URL` and `MAMBA_LLM_MODEL` to the
name your AI API serves (the self-check prints the served model list). An API key, if the endpoint needs
one, goes in OpenBao at `secret/mamba/llm` (key `api_key`). The client strips `<think>` reasoning blocks
from GLM and Qwen3 output and falls back automatically when an endpoint rejects `response_format`.

## How "read-only" is enforced

1. **No mutation code paths.** Every connector goes through `ReadOnlyClient`, which only has `get_json()` /
   `get_paged()`. It uses `__slots__`, so a write method can't be monkey-patched in.
2. **Transport guard.** Under it, `ReadOnlyTransport` refuses any method other than GET (and GETs with a body)
   before a socket is opened, raising `ReadOnlyViolation`.
3. **No login POSTs.** APIC uses X.509 **certificate request signing** (each GET is signed, no `aaaLogin`),
   Avi uses HTTP Basic per GET, Grafana uses a Viewer service-account token.
4. **Static test.** `tests/test_readonly.py` parses every connector module and fails the build on any
   `post/put/patch/delete/request/send/stream` call or a `"POST"`-style literal. It also checks that SMB opens
   are `rb` only and that every OpenBao policy line for `secret/` is `read` or `deny`.
5. **Device-side least privilege** (you configure): APIC user with `read-all`, Avi `Read-Only` role,
   Grafana `Viewer`, SMB share Read. Belt and braces.

The only writes The Watcher makes are to its **own** database (alerts, suggestions, chat history, pending memory
proposals, audit log).

## Loading real credentials (production)

`openbao-init` creates the `mamba-backend-ro` AppRole and generates the DB password, JWT key and Grafana
webhook HMAC secret. An admin then loads the read-only service accounts:

```bash
cd /opt/mamba-brain     # offline/bao-put.sh needs no bao CLI on the host; "-" prompts without echo
offline/bao-put.sh apic    username=mamba-ro cert_name=mamba private_key_pem=@mamba-ro.key
offline/bao-put.sh avi     username=mamba-ro password=-
offline/bao-put.sh grafana token=-
offline/bao-put.sh smb     username='CORP\svc-mamba-ro' password=-
```

Optional: `offline/bao-put.sh llm api_key=-` if your AI API needs a key. The script mints a 10-minute token
with the `mamba-admin-seed` policy from the root token in the `bao-keys` volume and revokes it afterwards.

Then set `MAMBA_DEMO_MODE=false` and the real endpoints in `.env`. The bootstrap stores the unseal key in a
private volume for a lab; for production use Shamir shares or auto-unseal (see `openbao/bootstrap.sh`).

**Grafana:** add a webhook contact point to `https://<mamba>/api/webhooks/grafana` and set its *HMAC signature*
secret to `secret/mamba/platform:grafana_webhook_secret` (timestamp header enabled).

**APIC cert auth:** create a local user `mamba-ro` with `read-all`, attach an X.509 cert named `mamba`
(`aaaUserCert`), keep the private key in OpenBao.

**Several ACI sites (one APIC cluster each):** list them in `.env`:

```bash
MAMBA_APIC_SITES=DC1=https://apic-dc1.dc.local,DC2=https://apic-dc2.dc.local
```

Each site uses `secret/mamba/apic/<NAME>` if it exists, otherwise the shared `secret/mamba/apic`. Create
the same `mamba-ro` user and certificate on every APIC to share one secret, or load one per site:

```bash
offline/bao-put.sh apic/DC2 username=mamba-ro cert_name=mamba private_key_pem=@mamba-ro-dc2.key
```

Chat evidence, MCP tools (`list_aci_sites`, and a `site` filter on the other ACI tools), alerts and the nightly
audit all cover every site, with each result labelled by site. The audit also flags sites on different
releases. When a site can't be reached, the answer and the audit say so instead of silently leaving it out. The
self-check prints one `apic:<NAME>` row per site.

## How The Watcher answers

There are no canned answers, and no keyword lists decide what it looks at. For every question the model
gets the **read-only tools** (fabric inventory, faults, tenants/EPGs/BDs, contracts, endpoint lookup, Avi
virtual services, pools and certificates, Grafana alerts, the Critical Environment panel, the audit findings,
the document search, and **recent configuration changes** from the APIC audit log: who changed what, when, and
old -> new values, so "what changed?" and "did a change cause this fault?" get real answers). It decides which to call, reads the results, follows leads (a fault on a node, a VS
with a down pool) for up to `MAMBA_LLM_TOOL_ROUNDS` rounds, and then answers. Filters are substrings, so any
phrasing, either language and any object naming convention work. Each answer reads live state again, and the
prompt carries the current local time, the configured sites and how many alerts and findings are open.

The model asks for all the tools it needs in one turn, and they run in parallel, so most answers take two
model calls: one to choose the tools and one to answer. Results already carry what the model tends to get
wrong when left to work it out: each fault names its node (name, role, pod), each switch line has its pod,
and every time is local with its age, such as "since 14:05 (2h 10m ago)".

Every tool result becomes numbered evidence ([L#] live, [S#] documents), and the deterministic pre-flight
checks ([C#]: inactive nodes, mixed or different releases, contracts with no provider or consumer, permit-any
filters, single-member pools, unreachable sites) run on it as it arrives. The model must cite them, and the
trace panel shows each tool call.

If the AI API can't do OpenAI tool calling (served without a tool-call parser), The Watcher notices the
rejection and falls back to a guided pipeline that picks the checks from the question. `python -m app.contract`
reports `ai-api / tool calling` so you know which one you will get before go-live. `MAMBA_LLM_TOOLS=off` forces
the guided pipeline.

**Evals with held-out questions:** `python -m app.evals` asks the dev set (`backend/evals/dev.json`) and
checks each answer for the facts the simulator holds. `--set heldout` asks questions that must never be used
for tuning, to show whether answers generalise. Each question can also list `wrong` patterns: facts the
simulator contradicts (a spine called a leaf, the wrong pod, a two-member pool called single-member). An
answer that matches one fails. `--repeat 3` asks each question three times to show answers that are only
sometimes right. Every answer prints when its first words appeared and how long each model round and the
tools took. Run it in demo mode or against the simulator only: it prints
answers. Example on the Mac rehearsal stack: `docker compose exec backend python -m app.evals --set heldout`.

**L3 eval set:** `python -m app.evals --set l3` asks 23 questions an L3 team asks across technologies:
fabric, VMware (VMM), F5, Palo Alto, FortiGate, Infoblox, NetBox, Kubernetes, Prometheus, ServiceNow, runbooks, plus two
boundaries (it must say it is read-only when asked to change something, and must say when it has no
integration, such as vCenter, instead of guessing). It turns on the integration templates' simulator by
itself (`MAMBA_INTEGRATIONS_SIM=inproc`). Each question names the system the answer must come from
(`tools_any`): a right-sounding answer from the wrong system fails. Results are summed per technology.
`tests/test_eval_sets.py` checks in CI, without a model, that every expected fact still exists in the
synthetic data and every required system is a real tool.

**On-prem AI API = LiteLLM.** Point `MAMBA_LLM_BASE_URL` at the LiteLLM proxy (`https://<host>/v1`), set
`MAMBA_LLM_MODEL` to the alias of the model that should chat and call tools (GLM), and optionally
`MAMBA_LLM_FAST_MODEL` to another alias (Qwen) for short background jobs. Put the LiteLLM virtual key in OpenBao
`secret/mamba/llm:api_key`. Parameters a backend doesn't accept (LiteLLM answers `UnsupportedParamsError`) are
dropped and remembered automatically. Tool calling needs the GLM deployment behind LiteLLM to have tool calling
enabled (for vLLM: `--enable-auto-tool-choice` with the model's tool-call parser); the contract test's
`ai-api / tool calling` row tells you before go-live, and the self-check fails if an alias isn't served.

**Is it The Watcher or the endpoint?** Each eval answer prints every model call as `Ns (waited Ms)`, where
"waited" is the time before the endpoint sent anything. Calls that time out or get 429/502/503/504 before any
words arrive are retried (`MAMBA_LLM_RETRIES`, default 2, after 2 s then 8 s), and evals count an answer that
still fails as `ENDPOINT`, apart from wrong answers. `python -m app.llmprobe` times the endpoint alone:
`--list` shows the served models, and `--model A --model B` compares them, plain and with The Watcher's tools.
Use it to pick a faster dev model, and run it on-prem to see the real AI API's latency.

**LLM latency:** GLM-5.x reasons at `max` effort by default, which is slow. The Watcher sends
`reasoning_effort=low` (`MAMBA_LLM_REASONING_EFFORT`, dropped automatically if the endpoint rejects it) and
allows up to `MAMBA_LLM_TIMEOUT_S` (180 s) of silence while the model is queued or thinking. It shows progress
in the trace while it waits.

## Proactive insights

The Watcher doesn't wait to be asked. Every hour (`proactive_insights` job) it records a few counts per ACI site
and controller (faults by severity, endpoints, EPGs, BDs, contracts, inactive nodes, Avi services down,
degraded pools) using small APIC count queries, and looks for:

- **Recurring alerts**: the same alert raised `MAMBA_INSIGHT_RECURRING_COUNT` (3) times in
  `MAMBA_INSIGHT_RECURRING_DAYS` (7) days. Every raise is kept for weeks, so a fault that clears and returns
  stands out instead of being cleared again.
- **Trends**: a count up by `MAMBA_INSIGHT_TREND_PCT` (25%) over a week, beyond a minimum absolute rise.
- **Capacity**: with `MAMBA_CAPACITY_LIMITS` (e.g. `aci.endpoints=60000,aci.epgs=15000`, per site) it projects
  the two-week growth and warns before a limit is reached, or at 80%.
- **Unplanned changes**: with `MAMBA_CHANGE_WINDOWS` (e.g. `Sun-Thu 08:00-18:00,Mon 22:00-02:00`) it lists APIC
  configuration changes made outside them in the last 24 hours, by whom.

Insights appear in the Suggestions panel (category `insight_*`) with the numbers behind them, in the
environment digest, and in The Watcher's `proactive_insights` tool, so "anything I should know?" gets a real
answer. Reruns update the same item, a person's Dismiss/Assign is kept, and an insight that no longer holds is
resolved. Counts stay on-prem and are pruned after `MAMBA_INSIGHT_RETENTION_DAYS` (45). Certificates, drift and
standards checks stay in the nightly audit.

## Integrations: any system, by config

The Watcher is not tied to specific products. Every system it reads is an **integration** with its own tools:

- **Built-in** connectors: Cisco ACI (many APIC sites), Cisco NDO, VMware Avi and Grafana. A site that doesn't
  run one turns it off with `MAMBA_INTEGRATIONS_DISABLED=avi,grafana`, so its tools are never offered.
- **Config-only** integrations: one YAML file per system in `./integrations` adds any JSON REST API (a CMDB,
  NetBox, vCenter, a firewall manager, ...) as read-only tools, `x_<name>_<endpoint>`. Credentials go in OpenBao
  `secret/mamba/integrations/<secret>`. No code and no new bundle import: copy the file in and
  `POST /api/integrations/reload`. See [integrations/README.md](../integrations/README.md).
- **Ready-made templates** (`backend/app/integrations/templates/`): NetBox, F5 BIG-IP, Palo Alto PAN-OS, FortiGate,
  Infoblox, Cisco ISE, Prometheus, ServiceNow (incidents, changes, CMDB) and Kubernetes. On-prem, adding one is
  copy, set `base_url`, store the read-only credentials. The simulator serves synthetic data for every template
  (port 8447, `MAMBA_INTEGRATIONS_SIM`), and the e2e gate runs the contract test against all of them.

Requests always go through the GET-only client. Only the fields a file lists, and at most `max_items` rows,
reach the model. The prompt names only the systems that are enabled, so The Watcher never assumes a product
that isn't there. `GET /api/integrations` (and MCP `list_integrations`) lists what is loaded and why a file
was rejected. The self-check and the contract test cover every integration, with counts and timings only.

## Environment digest email

At the times you choose (`MAMBA_DIGEST_TIMES`, local time, e.g. `08:00` or `08:00,17:00`) The Watcher emails the
team a short Hebrew briefing (RTL HTML plus plain text) through the on-prem Exchange relay: what changed and what
needs attention since the previous digest. It covers the alerts still open (new ones marked), the alerts that
cleared, the APIC configuration changes on every site, related alerts and the changes that may have caused them,
the audit findings opened, and the Avi certificates expiring within `MAMBA_DIGEST_CERT_DAYS` (14). The facts are
collected without the model. The model (`MAMBA_LLM_FAST_MODEL` if set) only writes the few summary lines, like a
senior colleague's briefing, and if it is unavailable a fixed Hebrew layout is used, so a digest is never skipped.
Sources that couldn't be read are named in the email.

Set `MAMBA_SMTP_HOST`, `MAMBA_DIGEST_FROM` and `MAMBA_DIGEST_TO` (internal addresses only). If the relay needs
a login, put `username` and `password` in OpenBao `secret/mamba/smtp`. Admins can see the email without sending
it at `GET /api/digest/preview` and send one now with `POST /api/digest/send`. It also appears as the
`environment_digest` job in the Jobs drawer. The preflight probes the relay's port.

## Critical-alert email

Separately from the daily digest, The Watcher can email the team the moment a critical alert is *verified*
(the same gate the Critical environment panel uses, so flaps and unconfirmed observations never mail). It uses
the same Exchange relay and login as the digest. It is **off until `MAMBA_ALERT_EMAIL_TO` is set** and
`MAMBA_SMTP_HOST` is configured. `MAMBA_ALERT_EMAIL_FROM` falls back to `MAMBA_DIGEST_FROM`. By default only
`critical` alerts mail; set `MAMBA_ALERT_EMAIL_MIN_SEVERITY=major` to include major ones too. One email is sent
per verification (an alert that clears and re-raises re-earns verification and mails again); a relay failure is
logged and never interrupts the poll.

## Large fabrics: what reaches the model and the APICs

**Indexed, not pasted.** Documents and approved team knowledge are chunked and embedded once (bge-m3 in
pgvector); each question retrieves only the few best chunks. Live data is never preloaded: the model asks for
it through read-only tools with filters, so the prompt depends on the question, not on the size of the fabric.

**Hard limits per answer.** Each tool result is cut at 40 rows / 6,000 characters with a "narrow the
filter" note; all tool results together are capped at `MAMBA_LLM_CONTEXT_CHARS` (60,000, about 15k tokens),
after which the model gets no more tools and must answer and say what it could not check. Chat history is
the newest turns that fit `MAMBA_LLM_HISTORY_CHARS` (6,000), each shortened.

**Gentle on the APICs.** Class queries are paged (1,000 objects a page, `MAMBA_APIC_PAGE_SIZE`) and filtered
on the APIC (fault severity, endpoint IP/MAC, audit-log time). At most `MAMBA_APIC_MAX_CONCURRENT` (3)
requests are in flight per APIC cluster, across every chat, watcher job and MCP client, and identical reads
within `MAMBA_APIC_CACHE_S` (20 s) share one response, including reads already in flight. Every site is one
entry in `MAMBA_APIC_SITES=NAME=url,...` and shares the `secret/mamba/apic` credentials unless it has its own.

`tests/test_scale.py` proves this on 8 simulated sites, each with 10k EPGs, 3k BDs, 2k contracts, 5k faults,
20k endpoints and 400 leaves. A model that asks for every tool, every round, gets one answer: each APIC
query is sent once, in pages, with at most 2 in flight per cluster in that test. The tool text stays inside
the budget, and a second answer inside the cache window costs only the time-based audit-log reads.
`SIM_APIC_SCALE=large` makes both simulator sites this size.

## NDO (Nexus Dashboard Orchestrator), read-only

NDO is used for part of the policy, so The Watcher answers "who owns this object?". It reads every NDO
schema and template, and compares them live with each site's APIC. For EPGs and BDs, each object is one of:
- **managed by NDO**, with its schema and template, and whether it is **stretched** across sites
- **site-local**: on one APIC only, made by hand
- **not deployed**: in a template for that site but missing on its APIC
- **orphaned**: NDO's `orchestrator:msc` annotation is on the APIC, but no template has the object any more

The Watcher tool is `ndo_orchestration` and the MCP tool is `get_ndo_orchestration`. Set `MAMBA_NDO_URL` and
put the API key of a **local Nexus Dashboard user with a read-only role** in OpenBao `secret/mamba/ndo`
(`username`, `api_key`). The key travels as the `X-Nd-Username` / `X-Nd-Apikey` headers on each GET, so there
is no login POST. If NDO names the sites differently from `MAMBA_APIC_SITES`, map them with
`MAMBA_NDO_SITE_MAP=NDO_NAME=DC1,...`. The self-check, contract test and preflight cover NDO when it is set.

## Alert correlation

Open alerts are grouped into incidents so the team sees one problem instead of five alerts. Two alerts join
when they share an anchor (the same fabric node, interface, BD/EPG/application profile, Avi virtual service or
pool, or an EPG where that pool's members are learned) and started within `MAMBA_CORRELATION_WINDOW_H` (6) hours
of each other. APIC configuration changes made up to `MAMBA_CORRELATION_CHANGE_LEAD_MIN` (120) minutes before an
incident started, on one of its objects, are listed as possible triggers. The grouping is deterministic, and
every link names the shared object, so an engineer can check it. The model only explains it: The Watcher
reads it with the `correlated_incidents` tool. It is also served at `GET /api/incidents`, in the MCP tool
`get_correlated_incidents`, and in the environment digest email.

## Documents and PDFs

The knowledge base indexes `.docx`, `.pptx`, `.vsdx`, `.pdf` and `.txt` from the share. PDFs go through
**Docling**, which reads the page layout with a local model, rebuilds tables (an IP plan stays a table, with
its rows intact) and keeps headings, so each section is indexed under its heading with its page number. The
models (layout, TableFormer, RapidOCR; a few hundred MB) are downloaded once by `offline/build-bundle.sh`
into `models/docling`, by the backend image itself so they match its Docling version. Nothing is fetched at
run time. Without them (`INSTALL_ML=false`) or if Docling fails on a file, PDFs fall back to their plain
text layer. Settings: `MAMBA_DOCLING` (`auto`/`on`/`off`), `MAMBA_DOCLING_FORMATS` (add `docx,pptx` to send
Office files through Docling too) and `MAMBA_DOCLING_OCR` for scanned PDFs (slow on CPU). The self-check
parses a sample PDF and reports whether the table survived. Try one file with
`docker compose exec backend python -m app.ingestion.docling_parser some.pdf`.

## Usage metrics (local only)

Every answer, from the chat, MCP `ask_the_watcher` or a read-only task, stores one row of numbers and
no text: who asked and from where, how long it took, when the first words arrived, which tools ran, retries,
context used, and whether it failed. `GET /api/metrics/usage?days=30` summarises them: questions per day,
active people, median and p90 answer time, the share of answers under 30 s, the failure rate and top
errors, feedback, and tool usage. Admins also see a per-person breakdown. For a report to management:

```bash
docker compose exec backend python -m app.metrics --days 30     # or --json
```
## Answer format

Answers to network, design and change questions lead with a **verdict** (Confirmed, Partly, Contradicted or
Unverifiable, shown as a coloured badge), then short evidence bullets, pushback and risks, and at most three
next read-only checks. Small talk and simple lookups stay plain. Every `[S#]`, `[L#]`, `[C#]` and `[A#]` in the
text is clickable: a live reading or a pre-flight check opens its raw data, and a document citation opens
**the exact passage** the answer used, highlighted between its neighbours, with the file path, heading, page
and when it was indexed (`GET /api/kb/chunks/{id}?around=1`).

## Attachments

Files go into the chat with the Attach button, by drag and drop, or by pasting a screenshot. They are read when they
arrive, on this server, and stored in the database. Nothing is added to the knowledge base.

| File | What The Watcher gets |
|---|---|
| Text: logs, configs, `show tech`, CSV, JSON | the sections (one per command), the time range and the lines that read like errors; it can then search the whole file and cites `[A1:1204]`, which opens the file at that line |
| Packet capture (`.pcap`, `.pcapng`) | conversations and what went wrong in them: no answer to a SYN, refused, resets, retransmissions, zero window, ICMP unreachable and MTU, ping loss, duplicate IPs, DNS failures. ERSPAN, GRE and VXLAN are opened. Only headers and DNS names are read, not the payload |
| Screenshot | its text (Latin letters and digits; the OCR models do not read Hebrew) through Docling's OCR (`INSTALL_ML=true`), and a description when the AI API serves a model that sees pictures |
| PDF, Word, PowerPoint, Visio, Excel | the text, as for the knowledge base |
| `.zip`, `.gz`, `.tar`, `.tgz` | the files inside, with limits on count and size |

* **Secrets:** passwords, keys and communities are blanked in the text The Watcher and teammates read. The original
  keeps them, so only the person who attached it and engineers can download it. Text inside a picture is not blanked
  in the picture itself.
* **Pictures:** before a model is trusted with a picture it must read a random number out of a test picture, because
  some APIs drop the picture silently and the model invents what it shows. Set `MAMBA_LLM_VISION_MODEL` when the model
  that sees pictures is not the main one. With neither OCR nor such a model, the chat says it can't read the picture.
* **Limits:** `MAMBA_ATTACHMENT_MAX_MB` (50) per file, `MAMBA_ATTACHMENT_MAX_FILES` (20) per conversation. A bigger
  limit than 200 MB also needs `client_max_body_size` in `proxy/nginx.conf`.
* **Kept for:** `MAMBA_ATTACHMENT_KEEP_DAYS` (30). Files of a saved investigation are kept as long as it exists. They
  are part of the database backup, so they add to its size.

## Investigations

A chat is private to the person who asked until they choose **Save as investigation**. From then on everyone who can
sign in can read it. Engineers can ask in it, attach files, pin a source from an answer, write notes, change the owner
and write the conclusion; viewers only read. Changes by a colleague appear without a reload, and a conclusion that a
colleague changed in the meantime is not overwritten.

The Watcher is given the title, what is known so far, the notes, the pinned evidence and the files with each question, so
whoever picks it up does not have to repeat them. It can write a first draft of the conclusion. Closing needs a
conclusion, and can also propose it as team knowledge: like any learning, that waits for an admin. Removing an
investigation makes its chat private again; once colleagues have worked in it, only an admin can. Every step is in the
audit log.

## Runbook-guided investigations

The Watcher follows the team's own procedures. A procedure is a runbook on the share (a `Runbooks` folder or a
title starting `RB-`) or an approved knowledge item of kind `procedure`. Each numbered step is classified as a
**check** (something to read), a **change** (anything that would modify a system) or an **escalation**.

When a problem may be covered by a runbook, The Watcher calls its `follow_procedure` tool, runs every check
step with its read-only tools, and answers as a checklist against the procedure: what each step found, with
citations, which step found the problem, and which steps it couldn't check. Change and escalation steps are
listed "for a human" with the runbook's rollback. It never claims to have done them.

`GET /api/procedures` lists the procedures and their parsed steps. `POST /api/investigations` with
`{procedure_id, target}` runs one as a read-only task, and the task's report is the step checklist.

## How The Watcher learns

It keeps learning from the team, always through a human: nothing becomes knowledge until an admin approves it
in **Memory**.

- **Taught**: any engineer teaches it a fact, a procedure, a team preference or a lesson from an incident
  (`POST /api/knowledge/teach` with `kind` fact | procedure | preference | lesson).
- **Proposed by The Watcher**: when a colleague tells it something durable in a conversation, it stages it with
  its `propose_learning` tool (at most two per answer, with who said it and why it matters) and says so.
- **Corrections**: a thumbs-down with the right answer (below).

Approved knowledge is indexed and retrieved like any team document. `GET /api/knowledge/learned` shows what it
has learned, by kind and source, who taught it, who approved it and **how many answers have used each item**, so
unused or stale knowledge stands out. An admin takes an item out with `POST /api/knowledge/{id}/retire`, giving
a reason that is kept for the record. Its tools grow the same way: new systems are added as integrations (above).

## Network map

The **Networks** page shows which sites, networks, VRFs and subnets The Watcher believes exist and what sits
inside what. The `network_map` job looks every `MAMBA_NETWORK_MAP_MINUTES` (60), or at once with **Look again**.

- **From APIC** (signed GETs only: `fvTenant`, `fvCtx`, `fvBD`, `fvRsCtx`, `fvSubnet`): each cluster is a site, a
  tenant is a network, then its VRFs, and its bridge domains as subnets. `infra` and `mgmt` are left out. A site that
  can't be read keeps what it had.
- **From the learned documents**: folder labels, the glossary, table rows with site / VRF / subnet / VLAN columns,
  device configs and names in the text. The knowledge pack is skipped, because its example names are not yours.
- **From the model**: it reads `MAMBA_NETWORK_MAP_READ_PASSAGES` (20) new passages per run for names the patterns
  miss. Only names that are really in the passage count. 0 turns this off.

Admins say what is right: confirm, change the kind, move (drag, or **Move to**), rename, add other names and a note,
merge two names of one thing, or mark something as not real. All of it is audited, and later looks never undo it.
**Undo our changes** goes back to the guess. Everyone else can look.

What it changes in the answers: confirmed sites, networks and VRFs join the glossary (so questions and searches by
any of their names work, and TAC reports mask them), the prompt names the confirmed sites and networks, and the
`network_map` tool (`get_network_map` over MCP) answers from the map, including what the team ruled out.

## Feedback on answers

Every answer in the chat has a thumbs up and a thumbs down. A thumbs down can say why (wrong fact, missing
something, out of date, not useful, too slow) and can give the correct answer. The correction is staged as a
pending memory proposal, so an admin reviews it in **Memory** like any other insight; once approved it is
indexed as team knowledge and The Watcher retrieves it next time. Nothing is learned without that approval,
and nothing leaves on-prem.

- `POST /api/chat/turns/{id}/feedback` (the engineer who asked; the chat stream's `saved` event carries the id)
- `GET /api/feedback/summary?days=30`: ratings, satisfaction, reasons, and which tools were behind the bad
  answers. The last 7 days are also in `/api/brain/status`.
- `GET /api/feedback` and `GET /api/feedback/eval-draft` (admin): the thumbs-down questions as a draft eval set
  in the `backend/evals` format. Fill in `facts` from each note and run it on-prem with
  `python -m app.evals --set <file>`, so the evals grow from real questions from the team.

## Backup, restore and upgrades

```bash
offline/backup.sh                    # -> backups/mamba-<date>/ ; about a minute of downtime
offline/restore.sh backups/mamba-2026...  [--config] [--yes]
```

A backup holds a Postgres dump, cold copies of the OpenBao data, unseal material and AppRole, the Postgres
data and its secret, and `.env` + `tls/`. **It contains the OpenBao unseal key and root token**, so keep it
admin-only. Restore was tested here: wipe everything, recreate, restore, and the users, alerts and secrets
come back. OpenBao unseals itself with the restored key, and the self-check passes.

**Upgrading** is installing the next bundle over the old one: `./install.sh` with the same `--dir`. `.env`,
`tls/`, the models and all data are kept. The backend migrates the database on start (`alembic upgrade
head`; see `backend/alembic/README.md` for the rule every schema change follows). Take a backup first.

## Teammates' PCs (Claude Code / Claude Desktop)

1. In the UI: **Connect PC** → *Generate token* (90-day JWT tied to the AD user).
2. Claude Code: put `client-hooks/claude-mcp-config.json` in the project's `.mcp.json` (or `~/.claude.json`),
   export `MAMBA_URL` and `MAMBA_MCP_TOKEN`. Claude Desktop: see `client-hooks/README.md` (offline `mcp-remote`).
3. Optional Stop hook: copy `session_distiller_hook.py` to `~/.claude/hooks/` and merge
   `claude-settings-hook.json` into `~/.claude/settings.json`. It extracts network insights from the session,
   drops anything secret-looking, and stages them as **pending** proposals for an admin to approve.

MCP tools: `ask_the_watcher`, `get_aci_recent_changes`, `get_correlated_incidents`, `get_ndo_orchestration`, `search_knowledge`, `get_critical_alerts`, `get_aci_faults`, `get_aci_contracts`,
`find_aci_endpoint`, `get_avi_virtual_services`, `get_avi_pools`, `get_avi_certificates`, `get_suggestions`
(all `readOnlyHint`), and `stage_insight` (writes a pending proposal only).

## How the pieces work

* **Critical triage** (`engine/critical_triage.py`): an observation must be seen on 2 consecutive polls (or
  already be older than 2 poll intervals) to be *verified*; >3 up/down transitions in 10 min ⇒ *suppressed*
  as flapping. Webhooks never resolve alerts by omission; the 2-min reconcile does.
* **Nightly audit** (`engine/nightly_audit.py`): read-only snapshot → pure checks (cert expiry ≤45 d,
  pools with <2 enabled members, contracts with no provider/consumer, permit-any filter in PROD, duplicate
  (shadowing) contracts, BD settings vs. standard, drift vs. last night's snapshot, VS/EPG not mentioned in any
  doc). Findings upsert by stable key so a human's Dismiss/Assign survives reruns.
* **Verify & Challenge** (`engine/reasoning.py`): plan (premises + objects) → retrieve (he/en) → observe
  (live GETs for the named objects) → deterministic challenges (no rollback, asymmetric routing, contract
  mismatch, no redundancy, undocumented objects) → answer only from numbered evidence `[S#]/[L#]/[C#]`.
* **SMB indexer** (`ingestion/smb_watcher.py`): size+mtime pre-check, then SHA-256; only changed files are
  re-parsed and re-embedded; deleted files are removed from the index.

## Development

```bash
cd backend && uv venv -p 3.12 && uv pip install -e '.[dev]'
.venv/bin/pytest -q            # sqlite, in-memory bus, simulator over HTTP, offline guard
.venv/bin/ruff check app tests
python scripts/make_sample_docs.py   # regenerate demo docs

cd frontend && npm install && npm run dev
```

**CI** (`.github/workflows/ci.yml`, every push and PR): backend tests and lint, frontend type check and build,
then `ci/e2e.sh`. That script runs the full stack as on-prem against the simulator (two APIC sites, Avi,
Grafana), behind the TLS proxy. It fails on any self-check FAIL, a chat that doesn't cover both sites, or a
single write attempt seen by the simulator. Run it locally with `MAMBA_VERSION=ci docker compose build backend
frontend && ci/e2e.sh`.

**Releases for the closed network.** Each import needs approval, so bundles are built only for releases worth
importing. Push a tag such as `v0.3.0` (or `v0.3.0-rc1` for a pre-release), or run *offline-bundle* by hand.
The workflow runs the e2e gate first, then builds the bundle on a native amd64 runner. It attaches the bundle to
the GitHub Release in parts under 2 GB, with checksums and `HOW-TO-IMPORT-<version>.txt`.

Production schema changes: `alembic revision --autogenerate -m "..." && alembic upgrade head`
(`init_db()` also creates tables on startup for convenience).

## Not done yet / next steps

* OpenBao listener TLS (today it is only reachable on the compose network and host loopback).
* More realistic simulator data, written by hand: no capture of on-prem data ever leaves the site.
* Per-tenant scoping of what each AD group may query.
