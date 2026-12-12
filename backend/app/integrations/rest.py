"""Config-only read-only REST integrations: add a system to The Watcher without new code.

Drop one YAML file per system into MAMBA_INTEGRATIONS_DIR (./integrations on the host, mounted read-only).
Every endpoint in it becomes a Watcher tool named `x_<integration>_<endpoint>`. Requests go through the same
GET-only ReadOnlyClient as every built-in connector, so a file can never make Mamba change anything.

    name: netbox                       # letters, digits, _ ; becomes part of the tool names
    title: NetBox (DCIM / IPAM)
    description: Source of truth for racks, devices, cables and IP prefixes.
    base_url: https://netbox.corp.local
    verify_tls: true                   # false only for a lab; the internal CA bundle is trusted already
    auth:                              # credentials live in OpenBao secret/mamba/integrations/<secret>
      type: header                     # none | bearer | header | basic
      secret: netbox                   # keys: token (bearer/header) or username + password (basic)
      header: Authorization            # header type only
      prefix: "Token "                 # put before the token, header type only
    endpoints:
      - name: devices
        description: Devices with site, role, status and primary IP. Filter with q (free text) or site.
        path: /api/dcim/devices/       # may hold {placeholders} filled from params marked in_path
        params:
          q: {description: free-text search}
          site: {description: site slug}
        fixed_params: {limit: 200}     # always sent
        items: results                 # dotted path to the list in the JSON (empty = the whole body)
        fields: [name, site.name, role.name, status.value, primary_ip.address]
        max_items: 50
        contract_params: {limit: 1}    # optional: what the on-prem contract test sends

Only the fields you list reach the model, and at most max_items rows, so the prompt stays small.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.config import get_secrets, get_settings
from app.connectors.readonly import ReadOnlyClient

log = logging.getLogger("mamba.integrations")

NAME = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
MAX_ITEMS_CAP = 200
CELL_CHARS = 160


class SpecError(ValueError):
    pass


@dataclass
class Param:
    name: str
    description: str = ""
    in_path: bool = False
    required: bool = False


@dataclass
class Endpoint:
    name: str
    description: str
    path: str
    params: list[Param] = field(default_factory=list)
    fixed_params: dict[str, Any] = field(default_factory=dict)
    items: str = ""
    fields: list[str] = field(default_factory=list)
    max_items: int = 50
    contract_params: dict[str, Any] = field(default_factory=dict)


@dataclass
class RestSpec:
    name: str
    title: str
    description: str
    base_url: str
    verify_tls: bool = True
    auth: dict[str, Any] = field(default_factory=dict)
    endpoints: list[Endpoint] = field(default_factory=list)
    source: str = ""

    def tool_name(self, ep: Endpoint) -> str:
        return f"x_{self.name}_{ep.name}"

    def tools(self) -> list[dict]:
        out = []
        for ep in self.endpoints:
            props = {p.name: {"type": "string", "description": p.description} for p in ep.params}
            out.append({"type": "function", "function": {
                "name": self.tool_name(ep),
                "description": f"[{self.title}] {ep.description}".strip()[:600],
                "parameters": {"type": "object", "properties": props,
                               "required": [p.name for p in ep.params if p.required]}}})
        return out


def _need(d: dict, key: str, where: str) -> Any:
    if not d.get(key):
        raise SpecError(f"{where}: '{key}' is required")
    return d[key]


def parse(data: dict, source: str = "") -> RestSpec:
    if not isinstance(data, dict):
        raise SpecError(f"{source}: not a mapping")
    name = str(_need(data, "name", source))
    if not NAME.match(name):
        raise SpecError(f"{source}: name {name!r} must be lowercase letters, digits or _ (max 24)")
    base = str(_need(data, "base_url", source))
    if not base.startswith(("https://", "http://")):
        raise SpecError(f"{source}: base_url must start with https:// or http://")
    auth = data.get("auth") or {"type": "none"}
    if auth.get("type", "none") not in ("none", "bearer", "header", "basic"):
        raise SpecError(f"{source}: auth.type must be none, bearer, header or basic")
    if auth.get("type", "none") != "none" and not auth.get("secret"):
        raise SpecError(f"{source}: auth.secret (the OpenBao secret name) is required")
    eps = []
    seen = set()
    for i, e in enumerate(_need(data, "endpoints", source)):
        where = f"{source} endpoint #{i + 1}"
        en = str(_need(e, "name", where))
        if not NAME.match(en) or en in seen:
            raise SpecError(f"{where}: name {en!r} must be unique, lowercase letters, digits or _")
        seen.add(en)
        path = str(_need(e, "path", where))
        if "://" in path or not path.startswith("/"):
            raise SpecError(f"{where}: path must be relative to base_url and start with /")
        params = [Param(k, str((v or {}).get("description", "")), bool((v or {}).get("in_path")),
                        bool((v or {}).get("required") or (v or {}).get("in_path")))
                  for k, v in (e.get("params") or {}).items()]
        for ph in re.findall(r"{(\w+)}", path):
            if ph not in {p.name for p in params if p.in_path}:
                raise SpecError(f"{where}: path placeholder {{{ph}}} needs a param with in_path: true")
        eps.append(Endpoint(en, str(_need(e, "description", where)), path, params, dict(e.get("fixed_params") or {}),
                            str(e.get("items") or ""), [str(f) for f in e.get("fields") or []],
                            max(1, min(int(e.get("max_items") or 50), MAX_ITEMS_CAP)),
                            dict(e.get("contract_params") or {})))
    return RestSpec(name, str(data.get("title") or name), str(data.get("description") or ""), base.rstrip("/"),
                    bool(data.get("verify_tls", True)), auth, eps, source)


def load_dir(path: str | Path | None = None) -> tuple[list[RestSpec], list[str]]:
    """(specs, errors). A broken file is reported and skipped: it never stops Mamba from starting."""
    import yaml

    d = Path(path or get_settings().integrations_dir)
    specs, errors, names = [], [], set()
    if not d.is_dir():
        return specs, errors
    for f in sorted([*d.glob("*.yaml"), *d.glob("*.yml")]):
        try:
            spec = parse(yaml.safe_load(f.read_text(encoding="utf-8")), f.name)
            if spec.name in names:
                raise SpecError(f"{f.name}: integration name {spec.name!r} is used twice")
            names.add(spec.name)
            specs.append(spec)
        except Exception as exc:
            errors.append(str(exc) if isinstance(exc, SpecError) else f"{f.name}: {type(exc).__name__}: {exc}")
            log.warning("integration file skipped: %s", errors[-1])
    return specs, errors


# ------------------------------------------------------------------ client --- #
def client_for(spec: RestSpec, transport: httpx.AsyncBaseTransport | None = None) -> ReadOnlyClient:
    s = get_settings()
    headers, auth = {"Accept": "application/json"}, None
    kind = spec.auth.get("type", "none")
    if kind != "none":
        sec = get_secrets().read(f"integrations/{spec.auth['secret']}") or {}
        if kind == "bearer":
            headers["Authorization"] = f"Bearer {sec.get('token', '')}"
        elif kind == "header":
            name = str(spec.auth.get("header") or "Authorization")
            headers[name] = f"{spec.auth.get('prefix', '')}{sec.get('token', '')}"
        elif kind == "basic":
            auth = httpx.BasicAuth(sec.get("username", ""), sec.get("password", ""))
    return ReadOnlyClient(f"x_{spec.name}", spec.base_url, headers=headers, auth=auth,
                          verify=s.tls_verify(spec.verify_tls), transport=transport)


def dig(obj: Any, dotted: str) -> Any:
    for part in [p for p in dotted.split(".") if p]:
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        import json

        v = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return str(v).replace("\n", " ")[:CELL_CHARS]


def build_request(ep: Endpoint, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    path, params = ep.path, dict(ep.fixed_params)
    known = {p.name: p for p in ep.params}
    for p in ep.params:
        if p.required and str(args.get(p.name) or "") == "":
            raise ValueError(f"parameter {p.name!r} is required")
    for k, v in args.items():
        if k not in known or v in (None, ""):
            continue  # the model may only send the params the file declares
        if known[k].in_path:
            path = path.replace("{" + k + "}", quote(str(v), safe=""))
        else:
            params[k] = v
    return path, params


async def query(client: ReadOnlyClient, ep: Endpoint, args: dict[str, Any]) -> tuple[int, list[dict]]:
    """(total rows, the first max_items rows reduced to the declared fields)."""
    path, params = build_request(ep, args)
    body = await client.get_json(path, params=params)
    items = dig(body, ep.items) if ep.items else body
    if items is None:
        items = []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        items = [{"value": items}]
    rows = []
    for it in items[:ep.max_items]:
        if ep.fields:
            rows.append({f: _cell(dig(it, f)) for f in ep.fields})
        elif isinstance(it, dict):
            rows.append({k: _cell(v) for k, v in list(it.items())[:12]})
        else:
            rows.append({"value": _cell(it)})
    return len(items), rows


def render(total: int, rows: list[dict]) -> str:
    if not rows:
        return "no results"
    lines = ["; ".join(f"{k}={v}" for k, v in r.items() if v != "") for r in rows]
    if total > len(rows):
        lines.append(f"…showing {len(rows)} of {total}: narrow the filter to see the rest.")
    return "\n".join(lines)
