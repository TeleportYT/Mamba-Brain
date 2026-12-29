"""Settings, OpenBao secret loader, and the pluggable on-prem LLM client.

No credential ever comes from the environment: the backend authenticates to
OpenBao with AppRole (role_id/secret_id dropped on a private volume by
openbao-init) and reads read-only service-account secrets at runtime.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("mamba.config")
_INLINE_COMMENT = re.compile(r"\s+#.*$", re.S)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MAMBA_", env_file=".env", extra="ignore")

    demo_mode: bool = True  # in-process fixture connectors + bundled sample docs
    auth_mode: str = ""  # ldap | demo. Empty = "demo" when demo_mode else "ldap"

    # Internal CA bundle (PEM) used to verify APIC / Avi / Grafana / LDAPS / vLLM.
    # Air-gapped sites almost always use a private CA; point this at it.
    ca_bundle: str = "/certs/ca.pem"

    # Database / cache
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "mamba"
    postgres_db: str = "mamba"
    database_url: str | None = None  # override (tests use sqlite)
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: str = "http://localhost:3000"

    # LLM (OpenAI-compatible, served on-prem by vLLM / Ollama / llama.cpp / TGI)
    llm_provider: str = "stub"  # openai_compat | stub
    llm_base_url: str = ""
    llm_model: str = "z-ai/glm-5.3-flash"
    # Optional second model for short background jobs (premise extraction, summaries). On a LiteLLM
    # proxy both are just its model aliases, e.g. MAMBA_LLM_MODEL=glm, MAMBA_LLM_FAST_MODEL=qwen.
    llm_fast_model: str = ""
    # Reading screenshots attached to a chat. "auto": use a model that proves it can see (it must read a test
    # picture first): llm_vision_model if set, else the main and fast models. "off": text recognition (OCR) only.
    llm_vision: str = "auto"
    llm_vision_model: str = ""
    # Longest silence allowed while waiting for the next streamed chunk (queues on shared
    # endpoints and long reasoning can delay the first token). Connect timeout is 10s.
    llm_timeout_s: float = 180.0
    llm_temperature: float = 0.1
    llm_max_tokens: int = 2048
    # Reasoning models (GLM-5.x) default to maximum thinking, which makes every answer slow.
    # Sent as `reasoning_effort` (low | high | max); "" = don't send. Dropped automatically if the
    # endpoint rejects it.
    llm_reasoning_effort: str = "low"
    # The premise/entity extraction call before each answer: give up quickly and fall back to regex.
    llm_plan_timeout_s: float = 25.0
    # How the assistant gathers facts. "auto": the model decides which read-only tools to call
    # (OpenAI tool calling), falling back to the guided pipeline if the endpoint rejects tools.
    # "off": always use the guided pipeline (for endpoints served without a tool-call parser).
    llm_tools: str = "auto"
    llm_tool_rounds: int = 6  # most tool-calling rounds per question before it must answer
    # Context budget per answer (characters; ~4 per token). Tool results past it are cut and the model is
    # told to answer; chat history is trimmed to the newest turns within its own budget.
    llm_context_chars: int = 60_000
    llm_history_chars: int = 6_000
    # Retries when the endpoint times out or answers 429/502/503/504 before sending anything
    # (busy shared endpoints). Each waits up to llm_timeout_s, so keep this small.
    llm_retries: int = 2
    # DEV ONLY (e.g. NVIDIA build.nvidia.com trial API from the connected PC). On-prem the
    # key, if any, comes from OpenBao secret/mamba/llm:api_key. Never commit it.
    llm_api_key: str = ""
    # LiteLLM keys that a login script issues and that expire: the command prints the key (or JSON with
    # key/token/access_token/api_key and optional expires_in) on stdout. It runs in the backend container with the
    # keys of OpenBao secret/mamba/llm as MAMBA_LLM_AUTH_<KEY> env vars (e.g. username, password). The key is
    # cached for llm_token_ttl_s (or expires_in minus a minute) and fetched again at once on a 401.
    # Scripts go in ./llm-auth on the host (mounted read-only at /app/llm-auth).
    llm_token_command: str = ""
    llm_verify_tls: bool = True  # false only if the AI API certificate cannot be trusted (self-signed, wrong name)
    # Some LiteLLM gateways allow-list the calling application (User-Agent) and reject others with 403.
    # Point the User-Agent at whatever the gateway expects, and add any extra headers it wants (JSON object or
    # k=v,k=v). These go on every call to the AI API only. Never put a secret in a header here; keys go in OpenBao.
    llm_user_agent: str = ""
    llm_extra_headers: str = ""
    llm_token_ttl_s: int = 3000

    # Embeddings
    embedder: str = "bge-m3"  # bge-m3 | hash
    # Local directory holding the bge-m3 snapshot. Nothing is ever downloaded at runtime.
    embedder_path: str = "/models/bge-m3"
    embedder_device: str = ""  # "" = auto, or cpu / cuda
    # Docling: layout-aware parsing (tables, headings, reading order) for PDFs and, optionally, Office files.
    # auto = use it when installed and its models are in docling_models; otherwise the built-in parsers.
    docling: str = "auto"  # auto | on | off
    docling_models: str = "/models/docling"
    docling_formats: str = "pdf"  # comma-separated: pdf, docx, pptx
    docling_ocr: bool = False  # OCR for scanned PDFs (RapidOCR, slow on CPU; text-layer PDFs don't need it)
    embedding_dim: int = 1024

    # Infrastructure endpoints
    apic_url: str = ""
    # Several APIC clusters (ACI sites): "DC1=https://apic-dc1.dc.local,DC2=https://apic-dc2.dc.local".
    # Empty = the single apic_url, reported as site apic_site_name.
    apic_sites: str = ""
    apic_site_name: str = "main"
    apic_page_size: int = 1000  # objects per APIC class-query page
    apic_max_objects: int = 100_000  # safety cap per class query
    # Load on the APICs: at most this many requests in flight per APIC cluster, and identical class queries
    # within this many seconds share one result (chats, the watcher jobs and MCP clients together).
    apic_max_concurrent: int = 3
    apic_cache_s: float = 20.0
    apic_verify_tls: bool = True
    avi_url: str = ""
    avi_api_version: str = "22.1.6"
    avi_tenant: str = "*"
    avi_verify_tls: bool = True
    # Several Avi controllers: NAME=url,... (like MAMBA_APIC_SITES). Like the APIC settings these only seed the
    # Sites page on first start; after that admins manage sites there.
    avi_sites: str = ""
    avi_site_name: str = "main"
    # Nexus Dashboard Orchestrator (read-only, ND API key in OpenBao secret/mamba/ndo). Empty = not used.
    ndo_url: str = ""
    ndo_verify_tls: bool = True
    ndo_site_map: str = ""  # NDO_SITE_NAME=MAMBA_SITE,... when NDO names sites differently

    # Integrations: built-ins a site doesn't run (e.g. "avi,grafana"), and the folder of YAML files that add
    # any other system as read-only REST tools without code (see app/integrations/rest.py).
    integrations_disabled: str = ""
    integrations_dir: str = "/app/integrations.d"
    # Off-site only: load every shipped template against the simulator ("https://sim:8447") or in-process
    # ("inproc"). Never set on-prem.
    integrations_sim: str = ""
    # External MCP servers The Watcher may call, one YAML file each (see app/integrations/mcp_servers.py), and how
    # often their allowed tools are re-listed.
    mcp_servers_dir: str = "/app/integrations.d/mcp"
    mcp_refresh_s: int = 300
    # Skills: folders of <name>/SKILL.md instruction packs The Watcher can load (see app/skills.py). Comma list;
    # the first folder wins when two hold the same skill name.
    skills_dirs: str = "/app/skills.d,/knowledge-pack/skills"
    grafana_url: str = ""
    grafana_verify_tls: bool = True
    smb_server: str = ""
    smb_share: str = "NetEng"
    smb_paths: str = "Standards,HLD,Runbooks"
    # The offline vendor/standards knowledge pack (Mamba-Knowledge repo), shipped in the bundle and mounted
    # read-only. Indexed next to the team's own documents; skipped when the folder is missing or empty.
    knowledge_pack_dir: str = "/knowledge-pack"
    # On-prem data brought into the closed network (docs, configs, exports, logs), mounted read-only and indexed
    # with the share. `_mamba.yaml` in a folder scopes its files (tenant, environment, ...); `glossary.yaml`
    # anywhere in it says what the site's names mean. See app/ingestion/onprem.py and docs/ONPREM-DATA.md.
    import_dir: str = "/imports"
    glossary_file: str = ""  # an extra glossary outside the import folder (optional)
    # Sanitized reports for vendor support (TAC). Masking rules: this file, else sanitize.yaml at the top of the
    # import folder, else built-in defaults (see app/engine/sanitize.py). With four-eyes on, the engineer who
    # approves a report for export must not be the one who made it.
    tac_sanitize_file: str = ""
    tac_four_eyes: bool = False
    # Files attached to a chat. The ones in a saved investigation are kept; the rest go after attachment_keep_days.
    # proxy/nginx.conf allows uploads up to 200 MB.
    attachment_max_mb: int = 50
    attachment_max_files: int = 20  # per conversation
    attachment_keep_days: int = 30
    # Knowledge sources (Sources page). The .env share and import folder above are copied in once; after that
    # the page is the source of truth. New material from a source with approval on waits in the review queue.
    sources_review_default: bool = True  # approval on for the sources copied from .env on first start
    # Extra folders mounted into backend+worker that the page may offer, "name=/path,...". The import folder
    # is always offered as "imports".
    source_roots: str = ""
    confluence_export_max_mb: int = 400  # biggest Confluence space export (.zip) read
    confluence_max_pages: int = 20000  # per Confluence source and sync
    # Learned knowledge not re-confirmed for this many days is flagged "to re-check" (0 = never).
    knowledge_stale_days: int = 180
    # How long the live product versions (APIC, Avi, vCenter) used to prefer matching docs are cached.
    live_versions_ttl_s: int = 1800

    # Active Directory
    ldap_url: str = ""
    ldap_base_dn: str = ""
    ldap_user_domain: str = ""
    # Optional: bind as sam@<suffix> (UPN) instead of DOMAIN\\sam, e.g. "corp.local".
    ldap_upn_suffix: str = ""
    # Access levels by AD group. Each takes one or more groups separated by ';' (a CN or a full DN).
    # Highest level wins; anyone in none of them is refused. More rules can be added on the Access page.
    ldap_admin_group: str = ""
    ldap_engineer_group: str = ""
    ldap_viewer_group: str = ""
    jwt_ttl_minutes: int = 12 * 60

    # Scheduler
    tz: str = "Asia/Jerusalem"

    # Alert correlation: alerts on a shared node/object within this many hours are one incident;
    # APIC changes up to this many minutes before an incident on its objects are possible triggers.
    correlation_window_h: float = 6.0
    correlation_change_lead_min: int = 120
    # The dashboard's incidents view: reuse one correlation pass for this long (all users, all tabs), wait at
    # most this long for a fresh one (then show the last result), and look up at most this many pool-member
    # IPs in the fabric per pass. Keeps a busy controller from stalling the web process (handoff F14).
    correlation_cache_s: int = 90
    correlation_timeout_s: float = 15.0
    # worker recomputes incidents this often (seconds); 0 = with the critical pollers (critical_poll_seconds)
    correlation_refresh_s: int = 0
    correlation_max_endpoint_lookups: int = 200

    # Environment digest email via the on-prem Exchange SMTP relay. Off until digest_times is set.
    digest_times: str = ""  # local times to send it, e.g. "08:00" or "08:00,17:00"
    digest_to: str = ""  # internal recipients, comma-separated (a distribution list is best)
    digest_from: str = ""  # e.g. the-watcher@corp.local (the relay must accept it)
    digest_cert_days: int = 14  # list Avi certificates expiring within this many days
    smtp_host: str = ""  # the Exchange relay / receive connector
    smtp_port: int = 25
    smtp_starttls: str = "auto"  # auto (if offered) | always | never; login, if any: OpenBao secret/mamba/smtp

    # Email the moment a critical alert is verified, via the same Exchange relay as the digest.
    # Off until alert_email_to is set. Sender falls back to digest_from.
    alert_email_to: str = ""  # internal recipients, comma/semicolon-separated; empty = off
    alert_email_from: str = ""  # e.g. the-watcher@corp.local; empty = use digest_from
    alert_email_min_severity: str = "critical"  # critical | major: the lowest severity that triggers an email
    critical_poll_seconds: int = 120
    smb_index_minutes: int = 15
    nightly_audit_cron: str = "0 2 * * *"

    # Triage
    flap_confirm_polls: int = 2          # must be seen on N consecutive polls
    flap_window_minutes: int = 10        # >N state changes in window => flapping
    flap_max_transitions: int = 3
    cert_expiry_warn_days: int = 45

    # Network map (Networks page): sites, networks, VRFs and subnets found on APIC and in the learned documents.
    network_map_minutes: int = 60
    network_map_read_passages: int = 20  # passages the model reads for names per run (0 = patterns only)

    # Proactive insights (hourly): The Watcher notices problems nobody asked about.
    insights_minutes: int = 60
    insight_recurring_count: int = 3  # an alert raised this many times ...
    insight_recurring_days: int = 7  # ... within this many days is "recurring"
    insight_trend_days: int = 7  # compare now with this many days ago
    insight_trend_pct: float = 25.0  # rise that counts as a trend
    insight_capacity_days: int = 30  # warn when a limit is projected within this many days
    # Per-site limits for capacity projections, metric=limit, e.g. "aci.endpoints=60000,aci.epgs=15000"
    capacity_limits: str = ""
    # When configuration changes are expected (local time). Changes outside are surfaced. Empty = off.
    # e.g. "Sun-Thu 08:00-18:00" or "Mon 22:00-02:00,Wed 22:00-02:00"
    change_windows: str = ""
    insight_retention_days: int = 45
    schedule_min_minutes: int = 15  # team checks ask the LLM and live systems: never more often than this
    schedule_job_min_minutes: int = 1  # overrides of built-in jobs (pollers)
    schedule_max: int = 50
    schedule_keep_runs: int = 30
    job_keep_runs: int = 50              # run history (steps + findings) kept per job in the Jobs panel
    seed_demo_history: bool = False  # simulator rehearsal: synthetic past incidents (always on in demo mode)

    @model_validator(mode="before")
    @classmethod
    def _strip_inline_comments(cls, data: Any) -> Any:
        """`VAR=value   # note` must mean `value`, whichever tool passed the .env on (handoff F4): Docker
        Compose versions differ on inline comments, and .env.example is written with them."""
        if isinstance(data, dict):
            return {k: _INLINE_COMMENT.sub("", v) if isinstance(v, str) and not v.startswith(("'", '"')) else v
                    for k, v in data.items()}
        return data

    @field_validator("llm_base_url")
    @classmethod
    def _llm_v1(cls, v: str) -> str:
        """An OpenAI-compatible base URL given as just the host (https://ai.dc.local) gets /v1 (handoff F9)."""
        v = v.strip()
        if v and httpx.URL(v).path in ("", "/"):
            return v.rstrip("/") + "/v1"
        return v

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url:
            return self.database_url
        pw = get_secrets().get("platform", "db_password", "mamba")
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{pw}@{self.postgres_host}:"
            f"{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def effective_auth_mode(self) -> str:
        return self.auth_mode or ("demo" if self.demo_mode else "ldap")

    def tls_verify(self, enabled: bool = True) -> bool | str:
        """httpx `verify=` value: the internal CA bundle when present, else system CAs."""
        if not enabled:
            return False
        return self.ca_bundle if self.ca_bundle and Path(self.ca_bundle).is_file() else True

    @property
    def smb_path_list(self) -> list[str]:
        return [p.strip() for p in self.smb_paths.split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


# --------------------------------------------------------------------------- #
# OpenBao
# --------------------------------------------------------------------------- #
class SecretStore:
    """Reads KV-v2 secrets under secret/mamba/<name> via AppRole.

    The AppRole policy (openbao/init-policies.hcl) grants `read` on the credential paths and write only on
    secret/mamba/sites/* (logins an admin sets on the Sites page), so a bug here cannot change any other
    secret, and the API never returns what is stored.
    """

    MOUNT = "secret"
    PREFIX = "mamba"

    def __init__(self, addr: str | None = None, approle_dir: str | None = None, ttl_s: int = 300):
        import os

        self.addr = addr or os.environ.get("BAO_ADDR", "http://openbao:8200")
        self.approle_dir = Path(approle_dir or os.environ.get("BAO_APPROLE_DIR", "/run/mamba-approle"))
        self.ttl_s = ttl_s
        self._client = None
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.RLock()
        self._refreshing: set[str] = set()
        self._missing: dict[str, tuple[float, Exception]] = {}

    @property
    def available(self) -> bool:
        return (self.approle_dir / "role_id").exists() and (self.approle_dir / "secret_id").exists()

    def _login(self):
        import hvac

        client = hvac.Client(url=self.addr, timeout=5)  # a down vault must not stall a caller for 30 s
        role_id = (self.approle_dir / "role_id").read_text().strip()
        secret_id = (self.approle_dir / "secret_id").read_text().strip()
        client.auth.approle.login(role_id=role_id, secret_id=secret_id)
        self._client = client
        return client

    def read(self, name: str) -> dict[str, Any]:
        """Cached. A stale entry is returned at once and refreshed in a background thread, so callers on the
        event loop only wait for OpenBao the first time a secret is read (see `aread` and `warm`)."""
        now = time.time()
        hit = self._cache.get(name)
        if hit and now - hit[0] < self.ttl_s:
            return hit[1]
        if not self.available:
            return {}
        if hit:
            self._refresh_later(name)
            return hit[1]
        miss = self._missing.get(name)
        if miss and now - miss[0] < self.ttl_s:
            raise miss[1]  # nothing stored there a moment ago (InvalidPath): don't ask OpenBao again yet
        return self._fetch(name)

    def _fetch(self, name: str) -> dict[str, Any]:
        with self._lock:  # one login at a time across threads
            client = self._client if self._client and self._client.is_authenticated() else self._login()
        try:
            resp = client.secrets.kv.v2.read_secret_version(
                path=f"{self.PREFIX}/{name}", mount_point=self.MOUNT, raise_on_deleted_version=True
            )
        except Exception as exc:
            if type(exc).__name__ == "InvalidPath":
                self._missing[name] = (time.time(), exc)
            raise
        data = resp["data"]["data"]
        self._cache[name] = (time.time(), data)
        self._missing.pop(name, None)
        return data

    def _refresh_later(self, name: str) -> None:
        with self._lock:
            if name in self._refreshing:
                return
            self._refreshing.add(name)

        def run() -> None:
            try:
                self._fetch(name)
            except Exception as exc:  # vault sealed or down: keep serving the last value, Health shows why
                log.warning("OpenBao refresh of %s failed: %s", name, type(exc).__name__)
            finally:
                with self._lock:
                    self._refreshing.discard(name)

        threading.Thread(target=run, name=f"bao-refresh-{name}", daemon=True).start()

    async def aread(self, name: str) -> dict[str, Any]:
        """`read` for async code: a cache miss waits for OpenBao in a thread, never on the event loop."""
        hit, miss = self._cache.get(name), self._missing.get(name)
        if hit or not self.available or (miss and time.time() - miss[0] < self.ttl_s):
            return self.read(name)
        return await asyncio.to_thread(self.read, name)

    async def warm(self, names: list[str]) -> None:
        """Read these into the cache off the event loop (startup), ignoring paths that hold nothing."""
        for n in dict.fromkeys(names):
            try:
                await self.aread(n)
            except Exception as exc:  # InvalidPath = nothing stored there (remembered for ttl_s)
                log.debug("OpenBao warm %s: %s", n, type(exc).__name__)

    def write(self, name: str, data: dict[str, Any]) -> None:
        """Only secret/mamba/sites/* is writable by the backend's policy (Sites page logins)."""
        if not name.startswith("sites/"):
            raise PermissionError("the backend only writes secret/mamba/sites/*")
        if not self.available:
            raise RuntimeError("OpenBao is not available (no AppRole credentials)")
        client = self._client if self._client and self._client.is_authenticated() else self._login()
        client.secrets.kv.v2.create_or_update_secret(path=f"{self.PREFIX}/{name}", secret=data,
                                                     mount_point=self.MOUNT)
        self._cache.pop(name, None)
        self._missing.pop(name, None)

    def get(self, name: str, key: str, default: Any = None) -> Any:
        try:
            return self.read(name).get(key, default)
        except Exception as exc:  # pragma: no cover - network path
            log.warning("OpenBao read %s/%s failed: %s", name, key, exc)
            return default


@lru_cache
def get_secrets() -> SecretStore:
    return SecretStore()


# --------------------------------------------------------------------------- #
# On-prem LLM client
# --------------------------------------------------------------------------- #
@dataclass
class ChatMessage:
    role: str
    content: str
    tool_calls: list[dict] | None = None  # assistant turn that asked for tools
    tool_call_id: str | None = None  # tool turn: which call this answers

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            d["tool_call_id"] = self.tool_call_id
        return d


RETRY_STATUS = {429, 502, 503, 504}

TOKEN_JSON_KEYS = ("key", "api_key", "token", "access_token")


class CommandToken:
    """An LLM key issued by a site login script (MAMBA_LLM_TOKEN_COMMAND), cached until it expires.
    The key is never logged; a failing script logs only its exit code."""

    def __init__(self, command: str, ttl_s: int, base_url: str = "", timeout_s: float = 60.0):
        self.command, self.ttl_s, self.base_url = command, ttl_s, base_url
        self.timeout_s = min(max(timeout_s, 10.0), 120.0)
        self._key = ""
        self._expires = 0.0
        self._lock: asyncio.Lock | None = None

    def _env(self) -> dict[str, str]:
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8",
               "MAMBA_LLM_BASE_URL": self.base_url}
        ca = os.environ.get("MAMBA_CA_BUNDLE", "")
        if ca:  # so curl, requests and Python's ssl trust the internal CA like Mamba does
            env.update(SSL_CERT_FILE=ca, REQUESTS_CA_BUNDLE=ca, CURL_CA_BUNDLE=ca)
        try:
            for k, v in (get_secrets().read("llm") or {}).items():
                if k != "placeholder" and isinstance(v, str):
                    env[f"MAMBA_LLM_AUTH_{re.sub(r'[^A-Za-z0-9]', '_', k).upper()}"] = v
        except Exception as exc:  # no OpenBao (dev): the script may not need credentials
            log.warning("LLM login script: OpenBao secret/mamba/llm unreadable: %s", type(exc).__name__)
        return env

    def parse(self, out: str) -> tuple[str, float]:
        """stdout -> (key, ttl seconds). Plain text: the last non-empty line. JSON: a key field + expires_in."""
        text = out.strip()
        ttl = float(self.ttl_s)
        if text.startswith("{"):
            try:
                data = json.loads(text)
            except ValueError:
                data = None
            if isinstance(data, dict):
                key = next((str(data[k]) for k in TOKEN_JSON_KEYS if data.get(k)), "")
                exp = data.get("expires_in")
                if isinstance(exp, int | float) and exp > 0:
                    ttl = min(ttl, max(float(exp) - 60, 30.0))
                return key.removeprefix("Bearer ").strip(), ttl
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return (lines[-1].removeprefix("Bearer ").strip() if lines else ""), ttl

    async def get(self, refresh: bool = False) -> str:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if refresh or not self._key or time.monotonic() >= self._expires:
                self._key, ttl = await self._run()
                self._expires = time.monotonic() + ttl
            return self._key

    async def _run(self) -> tuple[str, float]:
        proc = await asyncio.create_subprocess_exec(
            *shlex.split(self.command), env=self._env(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), self.timeout_s)
        except TimeoutError:
            proc.kill()
            raise RuntimeError(f"LLM login script timed out after {self.timeout_s:.0f}s") from None
        if proc.returncode != 0:
            raise RuntimeError(f"LLM login script failed (exit {proc.returncode}): run it by hand in the backend "
                               "container to see why")
        key, ttl = self.parse(out.decode("utf-8", "replace"))
        if not key:
            raise RuntimeError("LLM login script printed no key")
        return key, ttl


class _CommandAuth(httpx.Auth):
    """Bearer key from CommandToken; on a 401 the key is fetched again and the request retried once."""

    def __init__(self, source: CommandToken):
        self.source = source

    async def async_auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = f"Bearer {await self.source.get()}"
        response = yield request
        if response.status_code == 401:
            request.headers["Authorization"] = f"Bearer {await self.source.get(refresh=True)}"
            yield request


class ToolsUnsupported(RuntimeError):
    """The endpoint rejected a request carrying `tools` (served without a tool-call parser)."""


JSON_ONLY_HINT = {"role": "system", "content": "Reply with a single JSON object only."}


@dataclass
class LLMClient:
    """Pluggable LLM. Default speaks the OpenAI chat-completions protocol, which
    vLLM, Ollama (/v1), llama.cpp server and TGI all serve on-prem. The `stub`
    provider lets the stack run end to end with no GPU."""

    provider: str
    base_url: str
    model: str
    temperature: float = 0.1
    timeout_s: float = 180.0
    max_tokens: int = 2048
    api_key: str = ""
    verify: bool | str = True
    reasoning_effort: str = ""
    _http: httpx.AsyncClient | None = field(default=None, repr=False)
    _json_mode_supported: bool = field(default=True, repr=False)
    _effort_supported: bool = field(default=True, repr=False)
    tools_supported: bool = field(default=True)
    retries: int = 2  # extra attempts when the endpoint times out or is overloaded before answering
    retry_backoff_s: float = 2.0  # 2 s, then 8 s
    token_source: CommandToken | None = field(default=None, repr=False)  # expiring keys from a login script
    extra_headers: dict[str, str] = field(default_factory=dict)  # e.g. a User-Agent a gateway allow-lists

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            headers.update(self.extra_headers)
            from app.connectors.readonly import ssl_context

            self._http = httpx.AsyncClient(base_url=self.base_url.rstrip("/") + "/",
                                           timeout=httpx.Timeout(self.timeout_s, connect=10.0),
                                           headers=headers, verify=ssl_context(self.verify),
                                           auth=_CommandAuth(self.token_source) if self.token_source else None)
        return self._http

    async def health(self) -> dict[str, Any]:
        """GET /models: is the server up and serving the configured model?"""
        if self.provider == "stub":
            return {"ok": True, "provider": "stub", "models": []}
        r = await self._client().get("models", timeout=10)
        r.raise_for_status()
        ids = [m.get("id") for m in r.json().get("data", [])]
        return {"ok": self.model in ids, "provider": self.provider, "models": ids}

    def _body(self, messages: list[ChatMessage], max_tokens: int | None, json_mode: bool = False,
              stream: bool = False) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": max_tokens or self.max_tokens,
            "messages": [m.to_dict() for m in messages],
        }
        if stream:
            body["stream"] = True
        if json_mode:
            if self._json_mode_supported:
                body["response_format"] = {"type": "json_object"}
            else:
                body["messages"] = [*body["messages"], JSON_ONLY_HINT]
        if self.reasoning_effort and self._effort_supported:
            body["reasoning_effort"] = self.reasoning_effort
        return body

    def _drop_optional(self, body: dict[str, Any]) -> bool:
        """After a 400: forget the optional fields this endpoint rejects. True if a retry makes sense."""
        dropped = False
        if "response_format" in body:
            # Older vLLM / llama.cpp builds reject response_format: retry with a prompt-only JSON request.
            self._json_mode_supported = False
            body.pop("response_format")
            body["messages"] = [*body["messages"], JSON_ONLY_HINT]
            dropped = True
        if "reasoning_effort" in body:
            self._effort_supported = False
            body.pop("reasoning_effort")
            dropped = True
        return dropped

    async def complete(self, messages: list[ChatMessage], *, json_mode: bool = False,
                       max_tokens: int | None = None) -> str:
        if self.provider == "stub":
            return _stub_completion(messages, json_mode)
        body = self._body(messages, max_tokens, json_mode)
        r = await self._client().post("chat/completions", json=body)
        while r.status_code == 400 and self._drop_optional(body):
            r = await self._client().post("chat/completions", json=body)
        r.raise_for_status()
        content = strip_reasoning(r.json()["choices"][0]["message"].get("content") or "")
        return _strip_json_fence(content) if json_mode else content

    async def stream(self, messages: list[ChatMessage], max_tokens: int | None = None) -> AsyncIterator[str]:
        async for kind, text in self.stream_events(messages, max_tokens):
            if kind == "content":
                yield text

    async def _retrying(self, attempt) -> AsyncIterator[tuple[str, Any]]:
        """Run a streamed call; if the endpoint times out, drops the connection (reset, cut mid-read) or
        says it is overloaded (429/502/503/504) BEFORE any words or tool calls arrived, wait and try again.
        Hidden thinking doesn't count: retrying repeats nothing the user saw. Once words have arrived a
        retry would repeat them, so the error is raised instead. Yields ("retry", reason) before each retry."""
        for n in range(self.retries + 1):
            got = False
            try:
                async for item in attempt():
                    got = got or item[0] != "thinking"
                    yield item
                return
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                if got or n == self.retries or (code is not None and code not in RETRY_STATUS):
                    raise
                reason = f"HTTP {code}" if code else type(exc).__name__
                log.warning("LLM endpoint %s; retry %d/%d", reason, n + 1, self.retries)
                yield "retry", reason
                await asyncio.sleep(self.retry_backoff_s * (4 ** n))

    async def stream_events(self, messages: list[ChatMessage],
                            max_tokens: int | None = None) -> AsyncIterator[tuple[str, str]]:
        """Yields ("content", text) for the answer and ("thinking", "") while a reasoning model is
        still thinking (its reasoning itself is never shown or stored)."""
        async for item in self._retrying(lambda: self._stream_events_once(messages, max_tokens)):
            yield item

    async def _stream_events_once(self, messages: list[ChatMessage],
                                  max_tokens: int | None = None) -> AsyncIterator[tuple[str, str]]:
        if self.provider == "stub":
            for word in _stub_completion(messages, False).split(" "):
                yield "content", word + " "
            return
        body = self._body(messages, max_tokens, stream=True)
        for _attempt in range(3):
            async with self._client().stream("POST", "chat/completions", json=body) as r:
                if r.status_code == 400 and self._drop_optional(body):
                    continue
                r.raise_for_status()
                in_think = False
                async for line in r.aiter_lines():
                    if not line.startswith("data:") or line.strip().endswith("[DONE]"):
                        continue
                    choices = json.loads(line[5:].strip()).get("choices") or [{}]
                    d = choices[0].get("delta", {})
                    # Reasoning models (GLM-5.x, Qwen3) send `reasoning_content` or inline <think>.
                    if d.get("reasoning_content") or d.get("reasoning"):
                        yield "thinking", ""
                    delta = d.get("content")
                    if not delta:
                        continue
                    out = ""
                    while delta:  # a chunk may open and close a <think> block, or both
                        if in_think:
                            if "</think>" not in delta:
                                yield "thinking", ""
                                break
                            in_think, delta = False, delta.split("</think>", 1)[1].lstrip()
                        elif "<think>" in delta:
                            before, delta = delta.split("<think>", 1)
                            out, in_think = out + before, True
                        else:
                            out, delta = out + delta, ""
                    if out:
                        yield "content", out
                return

    async def stream_chat(self, messages: list[ChatMessage], tools: list[dict],
                          max_tokens: int | None = None) -> AsyncIterator[tuple[str, Any]]:
        """One streamed turn that may call tools. Yields ("content", text), ("thinking", "") and,
        at the end, ("tool_calls", [{"id", "name", "arguments"}]) if the model asked for tools.
        Raises ToolsUnsupported if the endpoint rejects `tools`."""
        async for item in self._retrying(lambda: self._stream_chat_once(messages, tools, max_tokens)):
            yield item

    async def _stream_chat_once(self, messages: list[ChatMessage], tools: list[dict],
                                max_tokens: int | None = None) -> AsyncIterator[tuple[str, Any]]:
        body = self._body(messages, max_tokens, stream=True)
        body["tools"], body["tool_choice"] = tools, "auto"
        for _attempt in range(3):
            async with self._client().stream("POST", "chat/completions", json=body) as r:
                if r.status_code == 400:
                    await r.aread()
                    if self._drop_optional(body):
                        continue
                    if not re.search(r"tool|function", r.text, re.I):  # e.g. prompt too long: not about tools
                        r.raise_for_status()
                    self.tools_supported = False
                    raise ToolsUnsupported(r.text[:300])
                r.raise_for_status()
                calls: dict[int, dict] = {}
                in_think = False
                async for line in r.aiter_lines():
                    if not line.startswith("data:") or line.strip().endswith("[DONE]"):
                        continue
                    choices = json.loads(line[5:].strip()).get("choices") or [{}]
                    d = choices[0].get("delta") or choices[0].get("message") or {}
                    if d.get("reasoning_content") or d.get("reasoning"):
                        yield "thinking", ""
                    for tc in d.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", len(calls)), {"id": "", "name": "", "arguments": ""})
                        slot["id"] = tc.get("id") or slot["id"]
                        fn = tc.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        args = fn.get("arguments")
                        slot["arguments"] += args if isinstance(args, str) else json.dumps(args) if args else ""
                    delta = d.get("content")
                    out = ""
                    while delta:
                        if in_think:
                            if "</think>" not in delta:
                                yield "thinking", ""
                                break
                            in_think, delta = False, delta.split("</think>", 1)[1].lstrip()
                        elif "<think>" in delta:
                            before, delta = delta.split("<think>", 1)
                            out, in_think = out + before, True
                        else:
                            out, delta = out + delta, ""
                    if out:
                        yield "content", out
                if calls:
                    out_calls = []
                    for i, c in sorted(calls.items()):
                        out_calls.append({**c, "id": c["id"] or f"call_{i}"})
                    yield "tool_calls", out_calls
                return


def strip_reasoning(text: str) -> str:
    """Drop <think>...</think> blocks some reasoning models emit inline."""
    import re

    return re.sub(r"<think>.*?</think>\s*", "", text, flags=re.S).strip()


def _strip_json_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1].rsplit("```", 1)[0]
    start, end = t.find("{"), t.rfind("}")
    return t[start:end + 1] if start >= 0 and end > start else t


def _stub_completion(messages: list[ChatMessage], json_mode: bool) -> str:
    """Deterministic offline stand-in so the pipeline is testable without a GPU."""
    if json_mode:
        return json.dumps({"premises": [], "entities": [], "intent": "question"})
    last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
    ctx = next((m.content for m in messages if m.role == "system" and "EVIDENCE" in m.content), "")
    n_evidence = ctx.count("[S")
    return (
        "[stub LLM] I reviewed "
        f"{n_evidence} evidence item(s) for: \"{last_user[:120]}\". "
        "Connect an on-prem model (MAMBA_LLM_PROVIDER=openai_compat) for real reasoning. "
        "Before acting: confirm a rollback step exists and check contract/pool symmetry."
    )


def _llm_headers() -> dict[str, str]:
    """User-Agent + extra headers for the AI API, from MAMBA_LLM_USER_AGENT and MAMBA_LLM_EXTRA_HEADERS."""
    s = get_settings()
    out: dict[str, str] = {}
    raw = (s.llm_extra_headers or "").strip()
    if raw:
        try:
            out = {str(k): str(v) for k, v in json.loads(raw).items()}
        except ValueError:
            for part in raw.split(","):
                if ":" in part or "=" in part:
                    k, _, v = part.partition(":" if ":" in part else "=")
                    if k.strip():
                        out[k.strip()] = v.strip()
    if s.llm_user_agent:
        out["User-Agent"] = s.llm_user_agent
    return out


@lru_cache
def _token_source() -> CommandToken:
    """One shared key for every LLM client (main and fast), so the login script runs once per expiry."""
    s = get_settings()
    return CommandToken(s.llm_token_command, s.llm_token_ttl_s, s.llm_base_url, s.llm_timeout_s)


@lru_cache
def get_llm(role: str = "main") -> LLMClient:
    """role "main": the model that answers chat and calls tools (MAMBA_LLM_MODEL).
    role "fast": short background jobs such as extraction and summaries (MAMBA_LLM_FAST_MODEL,
    e.g. the Qwen alias on LiteLLM); falls back to the main model when not set."""
    s = get_settings()
    model = (s.llm_fast_model or s.llm_model) if role == "fast" else s.llm_model
    return LLMClient(
        provider=s.llm_provider,
        base_url=s.llm_base_url,
        model=model,
        temperature=s.llm_temperature,
        timeout_s=s.llm_timeout_s,
        max_tokens=s.llm_max_tokens,
        reasoning_effort=s.llm_reasoning_effort,
        api_key=(s.llm_api_key or get_secrets().get("llm", "api_key", ""))
        if s.llm_provider != "stub" and not s.llm_token_command else "",
        token_source=_token_source() if s.llm_provider != "stub" and s.llm_token_command else None,
        verify=s.tls_verify(s.llm_verify_tls),
        extra_headers=_llm_headers(),
        tools_supported=s.llm_tools.lower() != "off",
        retries=s.llm_retries,
    )
