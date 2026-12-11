"""Settings, OpenBao secret loader, and the pluggable on-prem LLM client.

No credential ever comes from the environment: the backend authenticates to
OpenBao with AppRole (role_id/secret_id dropped on a private volume by
openbao-init) and reads read-only service-account secrets at runtime.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("mamba.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MAMBA_", env_file=".env", extra="ignore")

    demo_mode: bool = True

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
    llm_base_url: str = "http://vllm:8000/v1"
    llm_model: str = "Qwen/Qwen2.5-32B-Instruct"
    llm_timeout_s: float = 120.0
    llm_temperature: float = 0.1

    # Embeddings
    embedder: str = "bge-m3"  # bge-m3 | hash
    embedding_dim: int = 1024

    # Infrastructure endpoints
    apic_url: str = "https://apic.dc.local"
    apic_verify_tls: bool = True
    avi_url: str = "https://avi-controller.dc.local"
    avi_api_version: str = "22.1.6"
    avi_tenant: str = "*"
    avi_verify_tls: bool = True
    grafana_url: str = "https://grafana.dc.local"
    grafana_verify_tls: bool = True
    smb_server: str = "fileserver.dc.local"
    smb_share: str = "NetEng"
    smb_paths: str = "Standards,HLD,Runbooks"

    # Active Directory
    ldap_url: str = "ldaps://dc01.corp.local:636"
    ldap_base_dn: str = "DC=corp,DC=local"
    ldap_user_domain: str = "CORP"
    ldap_admin_group: str = "Mamba-Admins"
    ldap_engineer_group: str = "Mamba-Engineers"
    jwt_ttl_minutes: int = 12 * 60

    # Scheduler
    tz: str = "Asia/Jerusalem"
    critical_poll_seconds: int = 120
    smb_index_minutes: int = 15
    nightly_audit_cron: str = "0 2 * * *"

    # Triage
    flap_confirm_polls: int = 2          # must be seen on N consecutive polls
    flap_window_minutes: int = 10        # >N state changes in window => flapping
    flap_max_transitions: int = 3
    cert_expiry_warn_days: int = 45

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

    The AppRole policy (openbao/init-policies.hcl) only grants `read`, so even a
    bug here cannot write to OpenBao.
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

    @property
    def available(self) -> bool:
        return (self.approle_dir / "role_id").exists() and (self.approle_dir / "secret_id").exists()

    def _login(self):
        import hvac

        client = hvac.Client(url=self.addr)
        role_id = (self.approle_dir / "role_id").read_text().strip()
        secret_id = (self.approle_dir / "secret_id").read_text().strip()
        client.auth.approle.login(role_id=role_id, secret_id=secret_id)
        self._client = client
        return client

    def read(self, name: str) -> dict[str, Any]:
        now = time.time()
        hit = self._cache.get(name)
        if hit and now - hit[0] < self.ttl_s:
            return hit[1]
        if not self.available:
            return {}
        client = self._client if self._client and self._client.is_authenticated() else self._login()
        resp = client.secrets.kv.v2.read_secret_version(
            path=f"{self.PREFIX}/{name}", mount_point=self.MOUNT, raise_on_deleted_version=True
        )
        data = resp["data"]["data"]
        self._cache[name] = (now, data)
        return data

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


@dataclass
class LLMClient:
    """Pluggable LLM. Default speaks the OpenAI chat-completions protocol, which
    vLLM, Ollama (/v1), llama.cpp server and TGI all serve on-prem. The `stub`
    provider lets the stack run end to end with no GPU."""

    provider: str
    base_url: str
    model: str
    temperature: float = 0.1
    timeout_s: float = 120.0
    _http: httpx.AsyncClient | None = field(default=None, repr=False)

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout_s)
        return self._http

    async def complete(self, messages: list[ChatMessage], *, json_mode: bool = False) -> str:
        if self.provider == "stub":
            return _stub_completion(messages, json_mode)
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [m.__dict__ for m in messages],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = await self._client().post("/chat/completions", json=body)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
        if self.provider == "stub":
            for word in _stub_completion(messages, False).split(" "):
                yield word + " "
            return
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "stream": True,
            "messages": [m.__dict__ for m in messages],
        }
        async with self._client().stream("POST", "/chat/completions", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.startswith("data: ") or line.endswith("[DONE]"):
                    continue
                delta = json.loads(line[6:])["choices"][0].get("delta", {}).get("content")
                if delta:
                    yield delta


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


@lru_cache
def get_llm() -> LLMClient:
    s = get_settings()
    return LLMClient(
        provider=s.llm_provider,
        base_url=s.llm_base_url,
        model=s.llm_model,
        temperature=s.llm_temperature,
        timeout_s=s.llm_timeout_s,
    )
