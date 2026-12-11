# Used ONLY by a human admin (never by the backend) to load the real
# read-only service-account credentials into OpenBao.
path "secret/data/mamba/*" { capabilities = ["create", "update", "read"] }
