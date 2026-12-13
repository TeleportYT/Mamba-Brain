"""External MCP servers as read-only Watcher tools, by config only.

Drop one YAML file per server into MAMBA_MCP_SERVERS_DIR (./integrations/mcp on the host, mounted read-only):

    name: knowledge                    # lowercase letters, digits, _ (max 16); tools become m_<name>_<tool>
    title: Mamba-Knowledge search
    description: BM25 search over the offline vendor documentation pack.
    transport: stdio                   # stdio: a command run inside the backend container | http: a URL
    command: python3
    args: [/knowledge-pack/mcp/watcher_mcp.py]
    env: {MAMBA_CACHE_DIR: /tmp/mamba-knowledge-cache}
    env_secret: ""                     # optional: OpenBao secret/mamba/mcp/<name>, every key becomes an env var
    # url: https://inventory-mcp.corp.local/mcp     (http transport)
    # auth: {type: bearer, secret: inventory}      none | bearer | header (+ header, prefix); token in
    #                                               OpenBao secret/mamba/mcp/<secret>
    allow: [search, read_section, list_topics]     # REQUIRED: the exact tools The Watcher may call
    timeout_s: 20
    max_result_chars: 5000             # at most 5600

Read-only guarantees. MCP has no GET/POST split (every call is a JSON-RPC POST), so Mamba cannot inspect what a
third-party server does inside a tool. Instead, a tool is only offered to the model when ALL of these hold:

  * it is named in `allow` (no wildcards: an admin chooses each tool);
  * no word in its name is a write verb (set, delete, create, update, push, write, run, restart, ...);
  * the server does not mark it destructive (destructiveHint) or not read-only (readOnlyHint: false).

Anything refused is listed with its reason in GET /api/integrations, so an admin sees why. Only allow tools that
you know just read. Stdio servers start with a minimal environment (PATH, HOME, ...), never Mamba's own
variables or secrets; a server that needs a credential gets it from `env_secret`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import get_secrets, get_settings

log = logging.getLogger("mamba.mcp_servers")

NAME = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
ENV_KEY = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
TOOL_PREFIX = "m_"
MAX_RESULT_CHARS = 5600  # a tool result is capped at 6000 characters in all
MAX_SCHEMA_CHARS = 6000
MAX_ARGS_CHARS = 4000
PER_SERVER_CONCURRENCY = 2

# A tool whose name holds any of these words is never offered, even if allowed. Words, not substrings:
# "get_dataset" and "compute_paths" are fine, "set_vlan", "deleteNode" and "run-script" are not.
WRITE_VERBS = frozenset("""
set put post patch push create update upsert insert write save store delete del remove rm drop truncate purge
wipe erase destroy kill terminate stop start restart reboot reload shutdown shut enable disable apply deploy
undeploy install uninstall provision execute exec run invoke trigger send upload import commit merge rebase
revert rollback move mv rename copy cp add attach detach assign unassign grant revoke modify edit change
replace clear reset flush migrate upgrade downgrade scale approve reject close open lock unlock register
unregister subscribe unsubscribe sync submit publish
""".split())


class SpecError(ValueError):
    pass


@dataclass
class McpSpec:
    name: str
    title: str
    description: str
    transport: str  # stdio | http
    allow: list[str]
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    env_secret: str = ""
    cwd: str = ""
    url: str = ""
    auth: dict[str, Any] = field(default_factory=dict)
    verify_tls: bool = True
    timeout_s: float = 20.0
    max_result_chars: int = 5000
    source: str = ""

    @property
    def integration(self) -> str:
        return f"mcp_{self.name}"


@dataclass
class McpTool:
    server: str
    remote: str  # the name the server knows it by
    name: str  # the name The Watcher calls it by
    description: str
    parameters: dict

    def as_openai(self, title: str) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": f"[{title}] {self.description}".strip()[:600],
            "parameters": self.parameters}}


# ------------------------------------------------------------------- spec --- #
def _need(d: dict, key: str, where: str) -> Any:
    if not d.get(key):
        raise SpecError(f"{where}: '{key}' is required")
    return d[key]


def parse(data: dict, source: str = "") -> McpSpec:
    if not isinstance(data, dict):
        raise SpecError(f"{source}: not a mapping")
    name = str(_need(data, "name", source))
    if not NAME.match(name):
        raise SpecError(f"{source}: name {name!r} must be lowercase letters, digits or _ (max 16)")
    transport = str(data.get("transport") or ("http" if data.get("url") else "stdio"))
    if transport not in ("stdio", "http"):
        raise SpecError(f"{source}: transport must be stdio or http")
    allow = data.get("allow")
    if not isinstance(allow, list) or not allow or not all(isinstance(a, str) and a.strip() for a in allow):
        raise SpecError(f"{source}: 'allow' must list the exact tool names The Watcher may call")
    if any("*" in a or "?" in a for a in allow):
        raise SpecError(f"{source}: 'allow' takes exact tool names, not wildcards")
    spec = McpSpec(name=name, title=str(data.get("title") or name), description=str(data.get("description") or ""),
                   transport=transport, allow=[a.strip() for a in allow], source=source,
                   verify_tls=bool(data.get("verify_tls", True)),
                   timeout_s=max(1.0, min(float(data.get("timeout_s") or 20), 120.0)),
                   max_result_chars=max(500, min(int(data.get("max_result_chars") or 5000), MAX_RESULT_CHARS)))
    if transport == "stdio":
        spec.command = str(_need(data, "command", source))
        args = data.get("args") or []
        if not isinstance(args, list):
            raise SpecError(f"{source}: 'args' must be a list")
        spec.args = [str(a) for a in args]
        env = data.get("env") or {}
        if not isinstance(env, dict) or not all(ENV_KEY.match(str(k)) for k in env):
            raise SpecError(f"{source}: 'env' must map UPPER_CASE names to values")
        spec.env = {str(k): str(v) for k, v in env.items()}
        spec.env_secret = str(data.get("env_secret") or "")
        spec.cwd = str(data.get("cwd") or "")
    else:
        spec.url = str(_need(data, "url", source))
        if not spec.url.startswith(("https://", "http://")):
            raise SpecError(f"{source}: url must start with https:// or http://")
        auth = data.get("auth") or {"type": "none"}
        if auth.get("type", "none") not in ("none", "bearer", "header"):
            raise SpecError(f"{source}: auth.type must be none, bearer or header")
        if auth.get("type", "none") != "none" and not auth.get("secret"):
            raise SpecError(f"{source}: auth.secret is required (OpenBao secret/mamba/mcp/<secret>)")
        spec.auth = dict(auth)
    return spec


@lru_cache
def specs() -> tuple[tuple[McpSpec, ...], tuple[str, ...]]:
    """(specs, errors). A broken file is reported and skipped: it never stops Mamba from starting."""
    import yaml

    d = Path(get_settings().mcp_servers_dir)
    out, errors, names = [], [], set()
    if not d.is_dir():
        return (), ()
    for f in sorted([*d.glob("*.yaml"), *d.glob("*.yml")]):
        try:
            spec = parse(yaml.safe_load(f.read_text(encoding="utf-8")), f"mcp/{f.name}")
            if spec.name in names:
                raise SpecError(f"mcp/{f.name}: server name {spec.name!r} is used twice")
            names.add(spec.name)
            out.append(spec)
        except Exception as exc:
            errors.append(str(exc) if isinstance(exc, SpecError) else f"mcp/{f.name}: {type(exc).__name__}: {exc}")
            log.warning("MCP server file skipped: %s", errors[-1])
    return tuple(out), tuple(errors)


def enabled_specs() -> list[McpSpec]:
    from app import integrations

    off = integrations.disabled()
    return [s for s in specs()[0] if s.integration not in off and s.name not in off]


# ------------------------------------------------------------------ guard --- #
def words(name: str) -> list[str]:
    """`deleteNode` / `run-script` / `get_vlan` -> their lowercase words."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w for w in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if w]


def _attr(obj: Any, new: str, old: str) -> Any:
    """MCP SDK v2 renamed camelCase fields to snake_case; read whichever this version has."""
    fields = getattr(type(obj), "model_fields", None) or {}
    if new in fields or (not fields and hasattr(obj, new)):
        return getattr(obj, new, None)
    return getattr(obj, old, None)


def refusal(tool: Any, spec: McpSpec) -> str:
    """Why this tool may not be offered, or "" when it may."""
    name = str(getattr(tool, "name", ""))
    if name not in spec.allow:
        return "not in allow"
    bad = sorted({w for w in words(name) if w in WRITE_VERBS})
    if bad:
        return f"name has a write verb ({', '.join(bad)})"
    ann = getattr(tool, "annotations", None)
    if ann is not None:
        if _attr(ann, "read_only_hint", "readOnlyHint") is False:
            return "server marks it as not read-only"
        if _attr(ann, "destructive_hint", "destructiveHint") is True:
            return "server marks it as destructive"
    schema = _attr(tool, "input_schema", "inputSchema") or {"type": "object", "properties": {}}
    if len(json.dumps(schema, default=str)) > MAX_SCHEMA_CHARS:
        return "input schema too large"
    return ""


def tool_name(server: str, remote: str) -> str:
    return (TOOL_PREFIX + server + "_" + re.sub(r"[^A-Za-z0-9_]", "_", remote))[:64]


def _parameters(schema: Any) -> dict:
    s = dict(schema) if isinstance(schema, dict) else {}
    s.pop("$schema", None)
    s["type"] = "object"
    s.setdefault("properties", {})
    return s


# -------------------------------------------------------------- transport --- #
def _transport(spec: McpSpec):
    from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

    if spec.transport == "stdio":
        env = dict(spec.env)
        if spec.env_secret:
            sec = get_secrets().read(f"mcp/{spec.env_secret}") or {}
            env.update({str(k): str(v) for k, v in sec.items() if ENV_KEY.match(str(k))})
        kw: dict[str, Any] = {"env": env, "cwd": spec.cwd or None}
        try:  # a fresh process per session: nothing lingers between calls
            return StdioTransport(spec.command, spec.args, keep_alive=False, **kw)
        except TypeError:  # older fastmcp without keep_alive
            return StdioTransport(spec.command, spec.args, **kw)
    headers: dict[str, str] = {}
    kind = spec.auth.get("type", "none")
    if kind != "none":
        token = (get_secrets().read(f"mcp/{spec.auth['secret']}") or {}).get("token", "")
        if kind == "bearer":
            headers["Authorization"] = f"Bearer {token}"
        else:
            headers[str(spec.auth.get("header") or "Authorization")] = f"{spec.auth.get('prefix', '')}{token}"
    verify = get_settings().tls_verify() if spec.verify_tls else False
    try:
        return StreamableHttpTransport(spec.url, headers=headers, verify=verify)
    except TypeError:  # older fastmcp: TLS from the environment's CA bundle
        return StreamableHttpTransport(spec.url, headers=headers)


def _client(spec: McpSpec):
    from fastmcp import Client

    return Client(_transport(spec), timeout=spec.timeout_s)


# -------------------------------------------------------------- discovery --- #
_state: dict[str, Any] = {"at": 0.0, "tools": {}, "servers": {}, "retry": False}
_locks: dict[int, asyncio.Lock] = {}
_gates: dict[tuple[str, int], asyncio.Semaphore] = {}


def _loop_id() -> int:
    return id(asyncio.get_running_loop())


async def discover_one(spec: McpSpec) -> tuple[list[McpTool], dict]:
    t = time.perf_counter()
    try:
        async with _client(spec) as c:
            offered = await asyncio.wait_for(c.list_tools(), spec.timeout_s)
    except Exception as exc:
        log.warning("MCP server %s: discovery failed: %s", spec.name, exc)
        return [], {"name": spec.name, "status": "error", "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    "allowed": [], "refused": [], "missing": spec.allow, "offered": 0}
    tools, refused, taken = [], [], set()
    for tool in offered:
        why = refusal(tool, spec)
        if why == "not in allow":
            continue  # not chosen by the admin: not worth listing one by one
        name = tool_name(spec.name, tool.name)
        if not why and name in taken:
            why = "name clashes with another tool after shortening"
        if why:
            refused.append({"tool": tool.name, "reason": why})
            continue
        taken.add(name)
        tools.append(McpTool(spec.name, tool.name, name, str(getattr(tool, "description", "") or tool.name)[:560],
                             _parameters(_attr(tool, "input_schema", "inputSchema"))))
    seen = {getattr(x, "name", "") for x in offered}
    return tools, {"name": spec.name, "status": "ok", "error": "", "offered": len(offered),
                   "allowed": [x.remote for x in tools], "refused": refused,
                   "missing": [a for a in spec.allow if a not in seen],
                   "ms": int((time.perf_counter() - t) * 1000)}


async def discover() -> None:
    found = await asyncio.gather(*(discover_one(s) for s in enabled_specs()))
    tools: dict[str, McpTool] = {}
    servers: dict[str, dict] = {}
    for ts, st in found:
        servers[st["name"]] = st
        tools.update({x.name: x for x in ts})
    _state.update(at=time.monotonic(), tools=tools, servers=servers,
                  retry=any(st["status"] != "ok" for st in servers.values()))


async def ensure_fresh() -> None:
    """Discover allowed tools when nothing is known yet or the list is older than MAMBA_MCP_REFRESH_S."""
    if not enabled_specs():
        if _state["tools"] or _state["servers"]:
            _state.update(tools={}, servers={})
        return
    ttl = get_settings().mcp_refresh_s
    age = time.monotonic() - _state["at"]
    if _state["at"] and age < (min(ttl, 60) if _state["retry"] else ttl):
        return
    lock = _locks.setdefault(_loop_id(), asyncio.Lock())
    async with lock:
        if _state["at"] and time.monotonic() - _state["at"] < 1:
            return
        await discover()


def reload() -> None:
    specs.cache_clear()
    _state.update(at=0.0, tools={}, servers={}, retry=False)


def known_tools() -> list[McpTool]:
    enabled = {s.name for s in enabled_specs()}
    return [t for t in _state["tools"].values() if t.server in enabled]


def tools() -> list[dict]:
    titles = {s.name: s.title for s in enabled_specs()}
    return [t.as_openai(titles[t.server]) for t in known_tools()]


def tool_names_for(server: str) -> list[str]:
    return [t.name for t in known_tools() if t.server == server]


def server_status() -> list[dict]:
    out = []
    for s in specs()[0]:
        st = _state["servers"].get(s.name) or {"status": "not yet contacted", "offered": 0, "allowed": [],
                                                 "refused": [], "missing": [], "error": ""}
        out.append({"name": s.name, "title": s.title, "transport": s.transport, "allow": s.allow,
                    "enabled": s in enabled_specs(), **{k: v for k, v in st.items() if k != "name"}})
    return out


# ------------------------------------------------------------------- call --- #
def _render(result: Any, limit: int) -> str:
    parts: list[str] = []
    for item in getattr(result, "content", None) or []:
        kind = getattr(item, "type", "")
        if kind == "text":
            parts.append(str(getattr(item, "text", "")))
        elif kind == "resource" and hasattr(getattr(item, "resource", None), "text"):
            parts.append(str(item.resource.text))
        else:
            parts.append(f"[{kind or 'binary'} content omitted]")
    if not any(p.strip() for p in parts):
        sc = getattr(result, "structured_content", None)
        if sc is not None:
            parts = [json.dumps(sc, ensure_ascii=False, default=str)]
    text = "\n".join(parts).strip() or "No data."
    if len(text) > limit:
        text = text[:limit] + "\n…(truncated: ask for something narrower)"
    return text


async def call(name: str, args: dict[str, Any]) -> tuple[McpSpec, McpTool, str]:
    """Call an allowed tool. Refuses anything not discovered as allowed, re-checking the guard."""
    tool = _state["tools"].get(name)
    spec = next((s for s in enabled_specs() if tool and s.name == tool.server), None)
    if not tool or not spec:
        raise ValueError(f"unknown tool {name!r}")
    if tool.remote not in spec.allow or any(w in WRITE_VERBS for w in words(tool.remote)):
        raise PermissionError(f"{tool.remote!r} is not an allowed read-only tool")
    if len(json.dumps(args, default=str)) > MAX_ARGS_CHARS:
        raise ValueError("arguments too large")
    gate = _gates.setdefault((spec.name, _loop_id()), asyncio.Semaphore(PER_SERVER_CONCURRENCY))
    async with gate:
        async with _client(spec) as c:
            result = await asyncio.wait_for(c.call_tool(tool.remote, args, raise_on_error=False), spec.timeout_s)
    text = _render(result, spec.max_result_chars)
    if getattr(result, "is_error", False):
        text = "The tool reported an error: " + text
    return spec, tool, text
