# MCP servers (config only)

Each `*.yaml` file in this folder connects The Watcher to one external MCP server: a stdio server it starts
inside the backend container, or a Streamable HTTP server on the internal network. The tools you allow become
Watcher tools named `m_<name>_<tool>`. Two examples ship here as `*.yaml.example` (not loaded).

**Read-only.** MCP has no GET/POST split, so Mamba can't inspect what a tool does inside another team's server.
A tool is offered to the model only if all of these are true:

- it is listed in `allow` (exact names, no wildcards);
- no word in its name is a write verb (set, delete, create, update, push, write, run, restart, apply, ...);
- the server doesn't mark it `destructiveHint: true` or `readOnlyHint: false`.

`GET /api/integrations` lists every server with the tools it offered, the ones allowed, and each refused tool
with its reason. **Only allow tools you know just read**, and give Mamba a read-only account on that server.

Stdio servers start with a minimal environment (PATH, HOME, ...), never Mamba's own variables or secrets. If a
server needs a credential, put it in OpenBao at `secret/mamba/mcp/<env_secret>`: every key becomes an
environment variable. For HTTP servers, the token goes in `secret/mamba/mcp/<auth.secret>` (key `token`).

A stdio server must run with what's in the backend image (Python 3 standard library, or files you mount in).
Nothing is downloaded on-prem.

Reload with `POST /api/integrations/reload` (admin) or restart. The list of allowed tools is refreshed every
`MAMBA_MCP_REFRESH_S` seconds (default 300). Turn a server off with `MAMBA_INTEGRATIONS_DISABLED=mcp_<name>`.
`python -m app.contract` checks each server: connect, list tools, counts and refusals only.
