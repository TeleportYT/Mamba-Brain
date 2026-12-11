# Mamba Brain

On-prem, **strictly read-only** AI teammate and NOC portal for a data-center network team running
Cisco ACI, VMware Avi (NSX ALB) and Grafana alerting. Mamba verifies premises against your standards
documents and live state, and pushes back like a senior engineer instead of agreeing.

```
┌──────────────── Critical Environment ─┬──── Mamba Brain (status, trace) ────┬── Suggestions to Improve ──┐
│ verified ACI crit/maj faults,         │ watcher jobs · PC MCP clients ·     │ 02:00 audit: drift, certs, │
│ Avi VS down/degraded, Grafana alerts  │ indexed docs · live reasoning trace │ 1-member pools, contracts, │
│ (flaps filtered)                      │                                     │ missing docs               │
├───────────────────────────────────────┴──── Chat, Ask, and Assign Tasks (he/en) ─────────────────────────────┤
```

## Quick start (demo mode, no infrastructure needed)

```bash
cp .env.example .env          # MAMBA_DEMO_MODE=true by default
docker compose up --build
```

* UI: http://localhost:3000 (demo login: any username, password `mamba`; `admin*` usernames get the admin role)
* API docs: http://localhost:8000/docs
* MCP endpoint: http://localhost:8000/mcp/

Demo mode serves realistic APIC/Avi/Grafana fixtures **through the same read-only transport** as production
and indexes `backend/sample_docs/` (a .docx standard, .pptx HLD, .vsdx topology, an English runbook and a
Hebrew Windows-1255 notepad). The first worker boot runs one audit so the Suggestions panel isn't empty.

## Stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 15 (App Router, TS), Tailwind v4, shadcn/ui-style components (Radix) |
| API | Python 3.12, FastAPI, SSE live feed, FastMCP (Streamable HTTP) mounted at `/mcp/` |
| Data | PostgreSQL 16 + pgvector (HNSW cosine), Redis (pub/sub + job commands) |
| Scheduler | APScheduler in a separate `worker` container (so scaling the API never duplicates jobs) |
| Embeddings | `BAAI/bge-m3` via sentence-transformers, local, 1024-d (`INSTALL_ML=true`) |
| Parsers | python-docx, python-pptx, lxml Visio parser (shapes + connector graph), charset-normalizer (UTF-8/cp1255) |
| Auth | AD via ldap3 (LDAPS bind, nested-group check for `Mamba-Admins` / `Mamba-Engineers`), JWT sessions |
| Secrets | OpenBao, AppRole, read-only policy. No credentials in `.env` |

### Defaults I picked (all pluggable)

* **LLM:** any OpenAI-compatible on-prem endpoint (vLLM, Ollama `/v1`, llama.cpp server, TGI). Default model
  `Qwen/Qwen2.5-32B-Instruct` on vLLM, chosen for solid Hebrew + English and tool-style JSON output on a single
  80 GB GPU (or 2×48 GB). Set `MAMBA_LLM_PROVIDER=openai_compat`, `MAMBA_LLM_BASE_URL`, `MAMBA_LLM_MODEL`.
  `stub` (default in compose) runs the whole pipeline with no GPU and still prints the deterministic pushback.
* **Embedder:** compose defaults to `MAMBA_EMBEDDER=hash` so the demo starts fast. For real use build with
  `INSTALL_ML=true` and set `MAMBA_EMBEDDER=bge-m3` (≈2.3 GB model, cached in the `hf-cache` volume; for an
  air-gapped site pre-seed that volume).
* **Scheduler:** APScheduler instead of Celery: fewer moving parts, Redis is already there for "Run now".
* **Timezone:** `Asia/Jerusalem` for the 02:00 audit (`MAMBA_TZ`).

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

The only writes Mamba makes are to its **own** database (alerts, suggestions, chat history, pending memory
proposals, audit log).

## Loading real credentials (production)

`openbao-init` creates the `mamba-backend-ro` AppRole and generates the DB password, JWT key and Grafana
webhook HMAC secret. An admin then loads the read-only service accounts:

```bash
export BAO_ADDR=http://127.0.0.1:8200 BAO_TOKEN=<admin token with mamba-admin-seed policy>
bao kv put secret/mamba/apic    username=mamba-ro cert_name=mamba private_key_pem=@mamba-ro.key
bao kv put secret/mamba/avi     username=mamba-ro password=...
bao kv put secret/mamba/grafana token=glsa_...
bao kv put secret/mamba/smb     username='CORP\svc-mamba-ro' password=...
```

Then set `MAMBA_DEMO_MODE=false` and the real endpoints in `.env`. The bootstrap stores the unseal key in a
private volume for a lab; for production use Shamir shares or auto-unseal (see `openbao/bootstrap.sh`).

**Grafana:** add a webhook contact point to `https://<mamba>/api/webhooks/grafana` and set its *HMAC signature*
secret to `secret/mamba/platform:grafana_webhook_secret` (timestamp header enabled).

**APIC cert auth:** create a local user `mamba-ro` with `read-all`, attach an X.509 cert named `mamba`
(`aaaUserCert`), keep the private key in OpenBao.

## Teammates' PCs (Claude Code / Claude Desktop)

1. In the UI: **Connect PC** → *Generate token* (90-day JWT tied to the AD user).
2. Claude Code: put `client-hooks/claude-mcp-config.json` in the project's `.mcp.json` (or `~/.claude.json`),
   export `MAMBA_URL` and `MAMBA_MCP_TOKEN`. Claude Desktop: see `client-hooks/claude-desktop-config.json`.
3. Optional Stop hook: copy `session_distiller_hook.py` to `~/.claude/hooks/` and merge
   `claude-settings-hook.json` into `~/.claude/settings.json`. It extracts network insights from the session,
   drops anything secret-looking, and stages them as **pending** proposals for an admin to approve.

MCP tools: `ask_mamba`, `search_knowledge`, `get_critical_alerts`, `get_aci_faults`, `get_aci_contracts`,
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
.venv/bin/pytest -q            # 36 tests, sqlite + in-memory bus, no services needed
.venv/bin/ruff check app tests
python scripts/make_sample_docs.py   # regenerate demo docs

cd frontend && npm install && npm run dev
```

Production schema changes: `alembic revision --autogenerate -m "..." && alembic upgrade head`
(`init_db()` also creates tables on startup for convenience).

## Not done yet / next steps

* TLS everywhere (OpenBao listener, Next.js behind your reverse proxy, `secure` cookies are on outside demo).
* Docling as an optional higher-fidelity parser is in the `ml` extra but not yet wired in.
* Task results view in the UI (API exists: `GET /api/tasks`).
* Per-tenant scoping of what each AD group may query.
