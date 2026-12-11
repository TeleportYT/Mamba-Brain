# TLS material

Mounted into the stack:

| File | Used by | What to put here on-prem |
|---|---|---|
| `server.crt`, `server.key` | nginx proxy (UI/API/MCP), simulator | Cert for `MAMBA_HOSTNAME` issued by your internal CA (full chain in `server.crt`) |
| `ca.pem` | backend + worker: verifies APIC, Avi, Grafana, LDAPS, vLLM | Your internal root/intermediate CA bundle (PEM, several certs allowed) |

For a lab, `../offline/make-lab-certs.sh mamba.lab` creates a throwaway CA and server cert.
Teammates' PCs must trust the CA that signed `server.crt` for Claude Code's MCP connection.

Never commit real keys: `*.key` and `*.pem` here are git-ignored.
