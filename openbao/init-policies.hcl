# Mamba Brain backend policy: READ-ONLY access to its own credential paths, plus write on
# secret/mamba/sites/* only (logins set on the Sites page). The backend authenticates via AppRole and
# can never list other paths or manage OpenBao itself.

# Read-only service accounts for infrastructure (each of these accounts must
# ALSO be read-only on the device side: APIC "read-all" role, Avi "Read-Only"
# role, Grafana "Viewer" service account, SMB share-level Read).
path "secret/data/mamba/apic"     { capabilities = ["read"] }
path "secret/data/mamba/apic/*"   { capabilities = ["read"] }   # per-site APIC creds (MAMBA_APIC_SITES)
path "secret/data/mamba/avi"      { capabilities = ["read"] }
path "secret/data/mamba/grafana"  { capabilities = ["read"] }
path "secret/data/mamba/smb"      { capabilities = ["read"] }
path "secret/data/mamba/ldap"     { capabilities = ["read"] }

# Mamba's own platform secrets (JWT signing key, DB password, webhook HMAC).
path "secret/data/mamba/platform" { capabilities = ["read"] }

# Allow the token to look itself up / renew (no other auth operations).
path "auth/token/lookup-self" { capabilities = ["read"] }
path "auth/token/renew-self"  { capabilities = ["update"] }

# Explicit denies for clarity.
path "secret/metadata/*" { capabilities = ["deny"] }
path "sys/*"             { capabilities = ["deny"] }

# Optional API key for the on-prem AI API (OpenAI-compatible).
path "secret/data/mamba/llm"      { capabilities = ["read"] }
path "secret/data/mamba/ndo"      { capabilities = ["read"] }   # optional NDO API key (read-only ND user)
path "secret/data/mamba/integrations/*" { capabilities = ["read"] }   # config-only REST integrations
path "secret/data/mamba/smtp"     { capabilities = ["read"] }   # optional Exchange relay login (environment digest)

# Sites page (admins): logins for each APIC/Avi site are written here and read back only by the backend.
# The ONLY path the backend may write; the API never returns these values. The accounts themselves stay
# read-only on the devices.
path "secret/data/mamba/sites/*"  { capabilities = ["create", "update", "read"] }
