# LiteLLM login script (optional)

Only needed when the on-prem LiteLLM hands out keys through a login script that expire, instead of one
long-lived key for Mamba (simplest: ask the LiteLLM admins for a service key and load it with
`offline/bao-put.sh llm api_key=-`).

1. Put the site's script here (`/opt/mamba-brain/llm-auth/get-token.sh`, or `.py`). It runs inside the backend
   container (Debian slim: `sh`, `bash`, `python3` and `curl`). It must print the key on stdout, either alone
   (the last line is used, a leading `Bearer ` is dropped) or as JSON `{"key": "...", "expires_in": 3600}`
   (`token`, `access_token` and `api_key` also work). Anything else goes to stderr. Exit non-zero on failure.
2. Load the account it logs in with (a service account, not a person's):
   `offline/bao-put.sh llm username=svc-mamba password=-`. Each key of `secret/mamba/llm` reaches the script as
   `MAMBA_LLM_AUTH_<KEY>` (`MAMBA_LLM_AUTH_USERNAME`, `MAMBA_LLM_AUTH_PASSWORD`). It also gets
   `MAMBA_LLM_BASE_URL`, and `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE`/`CURL_CA_BUNDLE` pointing at `tls/ca.pem`.
3. In `.env`: `MAMBA_LLM_TOKEN_COMMAND=sh /app/llm-auth/get-token.sh` (and `MAMBA_LLM_TOKEN_TTL_S`, default
   3000 s, if the key lives shorter), then `docker compose up -d`.
4. Test: `docker compose exec backend python -m app.selfcheck` (the `llm` row). To debug the script itself:
   `docker compose exec backend sh /app/llm-auth/get-token.sh` (that one runs without the OpenBao values).

The key is kept in memory only, reused until it expires, and fetched again at once if LiteLLM answers 401.
Example for a script that posts the username and password and gets JSON back:

```sh
#!/bin/sh
set -eu
curl -sf "${MAMBA_LLM_BASE_URL%/v1}/login" -H 'Content-Type: application/json' \
  -d "{\"username\":\"$MAMBA_LLM_AUTH_USERNAME\",\"password\":\"$MAMBA_LLM_AUTH_PASSWORD\"}"
```
