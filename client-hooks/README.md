# Teammates' PCs

**Claude Code** (native remote MCP, nothing to install): merge `claude-mcp-config.json` into the
project's `.mcp.json`, set `MAMBA_URL` and `MAMBA_MCP_TOKEN` (UI > Connect PC). If Mamba's cert is
from an internal CA, set `NODE_EXTRA_CA_CERTS` to that CA's PEM.

**Claude Desktop** uses the `mcp-remote` bridge. It is shipped in the offline bundle
(`clients/mcp-remote-*.tgz`) so no npm registry is needed:

    npm install -g ./mcp-remote-*.tgz

then use `claude-desktop-config.json` (fix the URL, token, and CA path).

**Stop hook** (optional): `session_distiller_hook.py` + `claude-settings-hook.json`. Stdlib only.
