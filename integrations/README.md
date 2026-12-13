# Integrations (config only)

Each `*.yaml` file in this folder adds one system to The Watcher as **read-only** tools, with no code and no
new bundle import. Every endpoint becomes a tool the model can call (`x_<name>_<endpoint>`). Requests go through
Mamba's GET-only client, so a file can never change anything on the target system.

1. Copy a ready-made template from `backend/app/integrations/templates/` to this folder as `<name>.yaml` and
   set `base_url` (and the field list, if your version differs). Templates: NetBox, F5 BIG-IP, Palo Alto
   PAN-OS, FortiGate, Infoblox, Cisco ISE, Prometheus, ServiceNow, Kubernetes, and a generic bearer-token API
   (`_generic-bearer`). Each was exercised end to end against the simulator's synthetic data.
2. Put the system's **read-only** credentials in OpenBao at `secret/mamba/integrations/<auth.secret>`:
   `token` for `bearer`/`header` auth, or `username` + `password` for `basic`.
3. Reload: `POST /api/integrations/reload` (admin) or restart the backend. `GET /api/integrations` shows what
   loaded, its tools, and the reason any file was rejected.
4. Verify on-prem: `python -m app.selfcheck` and `python -m app.contract` test every integration. Reports hold
   only pass/fail, counts and timings.

Keep `fields` short and `max_items` small: only those fields, and at most that many rows, reach the model.
Turn off a built-in this site doesn't run with `MAMBA_INTEGRATIONS_DISABLED` (e.g. `avi,grafana`).

Files here stay in place on upgrade: the bundle ships only this README.

Not possible by config alone: APIs that need a POST to log in or to read (VMware vCenter's REST session,
Check Point's management API, Elasticsearch searches). Mamba's client is GET-only by design; those need a
built-in connector or a read-only proxy in front of them.

MCP servers are configured in `mcp/` (see [mcp/README.md](mcp/README.md)); skills live in `../skills/`.
