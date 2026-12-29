#!/usr/bin/env bash
# End-to-end check of the whole stack, exactly as it runs on-prem, against the simulator:
# OpenBao bootstrap, Postgres/pgvector, Redis, backend, worker, frontend, nginx TLS proxy,
# and the APIC (2 sites) / Avi / Grafana simulator with real request signing and auth.
#
#   ci/e2e.sh            # images mamba-brain/{backend,frontend}:$MAMBA_VERSION must exist (default: ci)
#
# Fails if: the self-check has any FAIL, the simulator saw a single write attempt, login or chat
# through the proxy fails, or the chat evidence does not cover both ACI sites.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export MAMBA_VERSION="${MAMBA_VERSION:-ci}"
# The proxy's host ports: 443/80 unless something on this machine already holds them (seen on a GitHub
# runner), then 9443/9080. Only the host side moves; inside the stack nothing changes.
# A listener on any address counts (a runner held 443 on a non-loopback IP, so a connect to 127.0.0.1 missed it).
busy() {
  if command -v ss >/dev/null; then ss -ltnH "sport = :$1" 2>/dev/null | grep -q . && return 0; fi
  (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}
HTTPS_PORT="${E2E_HTTPS_PORT:-$(busy 443 && echo 9443 || echo 443)}"
HTTP_PORT="${E2E_HTTP_PORT:-$(busy 80 && echo 9080 || echo 80)}"
[[ "$HTTPS_PORT" == 443 ]] || { echo "port 443 is in use on this host:"; (sudo ss -ltnp 2>/dev/null || ss -ltn) | grep -E ':(443|80) ' || true; }
ENV_FILE="$(mktemp)"
cat > "$ENV_FILE" <<ENV
MAMBA_VERSION=$MAMBA_VERSION
MAMBA_HTTPS_PORT=$HTTPS_PORT
MAMBA_HTTP_PORT=$HTTP_PORT
MAMBA_HOSTNAME=localhost
MAMBA_LLM_PROVIDER=stub
MAMBA_EMBEDDER=hash
INSTALL_ML=false
MAMBA_KNOWLEDGE_PACK_HOST_DIR=$ROOT/backend/tests/fixtures/knowledge-pack
ENV
DC=(docker compose --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.sim.yml -p mamba-e2e)
OUT="${E2E_OUT:-$ROOT/ci/out}"
mkdir -p "$OUT"
cleanup() {
  "${DC[@]}" logs --no-color > "$OUT/compose.log" 2>&1 || true
  [[ "${E2E_KEEP:-}" == 1 ]] || "${DC[@]}" down -v > /dev/null 2>&1 || true
  rm -f "$ENV_FILE"
}
trap cleanup EXIT

[[ -f tls/server.crt ]] || offline/make-lab-certs.sh localhost
"${DC[@]}" up -d --no-build --pull never --wait --wait-timeout 240

echo "==> self-check (against the simulator)"
"${DC[@]}" exec -T backend python -m app.selfcheck --json /tmp/selfcheck.json | tee "$OUT/selfcheck.txt"
grep -q "apic:DC1" "$OUT/selfcheck.txt" && grep -q "apic:DC2" "$OUT/selfcheck.txt"

echo "==> login + chat through the TLS proxy"
C=(curl -sS --fail --cacert tls/ca.pem --resolve "localhost:$HTTPS_PORT:127.0.0.1" --noproxy '*')
TOKEN=$("${C[@]}" -H 'content-type: application/json' -d '{"username":"admin","password":"mamba"}' \
  "https://localhost:$HTTPS_PORT/api/auth/login" | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')
"${C[@]}" -N -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"message":"What is the status of our ACI sites and which EPGs do we have?"}' \
  "https://localhost:$HTTPS_PORT/api/chat" > "$OUT/chat.sse"
python3 - "$OUT/chat.sse" <<'PY'
import json, sys
evs = [json.loads(l[5:]) for l in open(sys.argv[1]) if l.startswith("data:")]
titles = [c["title"] for e in evs if e.get("type") == "citations" for c in e["citations"]]
need = ["APIC fabric inventory - site DC1", "APIC fabric inventory - site DC2",
        "APIC tenants, EPGs and BDs - site DC1", "ACI sites run different releases"]
missing = [n for n in need if not any(t.startswith(n) for t in titles)]
types = [e.get("type") for e in evs]
assert "done" in types, "chat stream did not finish"
assert types[-1] == "saved" and evs[-1].get("turn_id"), "answer was not saved (no turn id to rate it by)"
assert not missing, f"chat evidence missing: {missing}"
assert any(e.get("type") == "token" for e in evs), "no answer tokens"
print(f"chat OK: {len(titles)} citations, {sum(e.get('type') == 'token' for e in evs)} tokens")
PY

echo "==> UI and MCP reachable"
# an attached file bigger than the proxy's default body limit arrives, is read and can be searched
python3 -c 'print("\n".join(f"line {i} ok" for i in range(300000)) + "\nEthernet1/12 is down")' > "$OUT/big.log"
AID=$("${C[@]}" -H "authorization: Bearer $TOKEN" --data-binary @"$OUT/big.log" \
  "https://localhost:$HTTPS_PORT/api/attachments?name=big.log" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
"${C[@]}" -H "authorization: Bearer $TOKEN" "https://localhost:$HTTPS_PORT/api/attachments/$AID?find=is%20down" \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["matches"] == 1 and r["rows"][0]["n"] == 300001, r["matches"]'
rm "$OUT/big.log"
"${C[@]}" -o /dev/null "https://localhost:$HTTPS_PORT/"
"${C[@]}" -o /dev/null -X POST -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"e2e","version":"1"}}}' \
  "https://localhost:$HTTPS_PORT/mcp/"

echo "==> scheduled jobs really run in the worker container (heartbeat, warm-start runs, Run now)"
for i in $(seq 1 30); do
  "${C[@]}" -H "authorization: Bearer $TOKEN" "https://localhost:$HTTPS_PORT/api/watchers/status" > "$OUT/worker.json"
  grep -q '"worker":"up"' "$OUT/worker.json" && break
  sleep 3
done
grep -q '"worker":"up"' "$OUT/worker.json" || { echo "worker heartbeat missing:"; cat "$OUT/worker.json"; "${DC[@]}" logs worker | tail -50; exit 1; }
"${C[@]}" -o /dev/null -X POST -H "authorization: Bearer $TOKEN" "https://localhost:$HTTPS_PORT/api/watchers/proactive_insights/run"
for i in $(seq 1 40); do
  "${C[@]}" -H "authorization: Bearer $TOKEN" "https://localhost:$HTTPS_PORT/api/watchers" > "$OUT/jobs.json"
  python3 - "$OUT/jobs.json" <<'PY' && break
import json, sys
jobs = {j["id"]: j for j in json.load(open(sys.argv[1]))}
need = ["aci_critical", "avi_critical", "grafana_critical", "smb_index", "proactive_insights"]
sys.exit(0 if all(jobs[j]["last_status"].startswith("ok:") for j in need) else 1)
PY
  sleep 3
done
if python3 - "$OUT/jobs.json" <<'PY'
import json, sys
jobs = {j["id"]: j for j in json.load(open(sys.argv[1]))}
bad = {j: jobs[j]["last_status"] or "never ran" for j in
       ["aci_critical", "avi_critical", "grafana_critical", "smb_index", "proactive_insights"]
       if not jobs[j]["last_status"].startswith("ok:")}
assert not bad, f"jobs did not run in the worker: {bad}"
print("jobs OK:", ", ".join(f"{k} {v['last_duration_ms']} ms" for k, v in jobs.items() if v["last_run"]))
PY
then :; else "${DC[@]}" logs worker | grep -v httpx | tail -60; exit 1; fi

echo "==> golden retrieval queries on Postgres (keyword + vector search, knowledge pack mounted)"
"${DC[@]}" exec -T backend python -m app.retrieval --set demo | tee "$OUT/retrieval.txt"

echo "==> contract test against the simulator (report must hold no fabric data)"
"${DC[@]}" exec -T backend python -m app.contract | tee "$OUT/contract.txt"
grep -q " 0 fail" "$OUT/contract.txt"
for x in x_netbox x_f5 x_panos x_fortigate x_infoblox x_ise x_prometheus x_servicenow x_k8s; do
  grep -q "$x" "$OUT/contract.txt" || { echo "contract test did not cover integration template $x"; exit 1; }
done
! grep -Eq "EPG_|uni/|tn-|10\.0\." "$OUT/contract.txt"

echo "==> system check (one report for the whole system; must name nothing real)"
"${DC[@]}" exec -T backend python -m app.syscheck | tee "$OUT/syscheck.txt"
grep -q " 0 fail" "$OUT/syscheck.txt"
for x in health self-check contract jobs access networks knowledge; do
  grep -qx "$x" "$OUT/syscheck.txt" || { echo "system check has no '$x' part"; exit 1; }
done
! grep -Eq "DC1|DC2|EPG_|uni/|tn-|10\.0\.|localhost|https?:" "$OUT/syscheck.txt"

echo "==> Sites page: seeded from .env, each site tested, a login written to OpenBao from the page"
SIM_CREDS=$("${DC[@]}" exec -T sim cat /sim-data/creds.json)
python3 - "$HTTPS_PORT" "$TOKEN" "$SIM_CREDS" <<'PY' | tee "$OUT/sites.txt"
import json, ssl, sys, urllib.request
port, token, creds = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
ctx = ssl.create_default_context(cafile="tls/ca.pem")
def call(method, path, body=None):
    req = urllib.request.Request(f"https://localhost:{port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"authorization": f"Bearer {token}", "content-type": "application/json"})
    with urllib.request.urlopen(req, context=ctx) as r:
        return json.loads(r.read() or b"null")
sites = call("GET", "/api/sites")["sites"]
names = sorted((s["kind"], s["name"]) for s in sites)
assert names == [("apic", "DC1"), ("apic", "DC2"), ("avi", "AVI-DC1"), ("avi", "AVI-DC2")], names
for s in sites:
    t = call("POST", f"/api/sites/{s['id']}/test")
    print(s["kind"], s["name"], t["status"], [st["step"] for st in t["steps"]])
    assert t["status"] == "pass", t
# each controller is read with its own release as X-Avi-Version (22.1.6 refuses 31.1.1 and the other way round)
for s in sites:
    if s["kind"] == "avi":
        t = call("POST", f"/api/sites/{s['id']}/test")
        want = "31.1.1" if s["name"] == "AVI-DC2" else "22.1.6"
        assert any(want in st["detail"] for st in t["steps"]), t
avi = next(s for s in sites if s["kind"] == "avi")
st = call("PUT", f"/api/sites/{avi['id']}/credentials", creds["avi"])  # real OpenBao: policy allows sites/* only
assert st["from"] == "page" and st["path"] == f"secret/mamba/sites/{avi['id']}", st
assert call("POST", f"/api/sites/{avi['id']}/test")["status"] == "pass"
assert creds["avi"]["password"] not in json.dumps(call("GET", "/api/sites"))
print("sites OK")
PY
grep -q "sites OK" "$OUT/sites.txt"

echo "==> preflight network probes (DNS, TCP, TLS verified against tls/ca.pem) against the simulator"
PF_ENV="$(mktemp)"
printf '%s\n' "MAMBA_APIC_SITES=DC1=https://localhost:8443,DC2=https://localhost:8446" \
  "MAMBA_AVI_URL=https://localhost:8444" "MAMBA_GRAFANA_URL=https://localhost:8445" \
  "MAMBA_LLM_BASE_URL=https://localhost:$HTTPS_PORT/api" > "$PF_ENV"
offline/preflight.sh --env "$PF_ENV" --ca tls/ca.pem | tee "$OUT/preflight.txt" || true
rm -f "$PF_ENV"
for l in apic:DC1 apic:DC2 avi grafana ai-api; do
  grep -Eq "PASS +$l +DNS, TCP [0-9]+ and TLS" "$OUT/preflight.txt" || { echo "preflight probe failed for $l"; exit 1; }
done

if [[ -n "${E2E_UI_SMOKE_DIR:-}" ]]; then  # a folder with playwright installed (see ci.yml)
  echo "==> UI smoke: every page at 1366x768 and 1680x1000, no console errors, no failed API calls"
  cp ci/ui-smoke.mjs "$E2E_UI_SMOKE_DIR/"
  (cd "$E2E_UI_SMOKE_DIR" && BASE="https://localhost:$HTTPS_PORT" OUT="$OUT" node ui-smoke.mjs)
fi

echo "==> read-only proof: the simulator must have seen zero write attempts"
STATS=$(curl -sS -k --noproxy '*' https://127.0.0.1:8443/sim/stats)
echo "$STATS" | tee "$OUT/sim-stats.json"
python3 -c 'import json,sys; s=json.loads(sys.argv[1]); w={k:v for k,v in s.items() if k.endswith(".writes")}; assert not w, f"WRITES: {w}"; assert s.get("apic-dc2.requests"), "DC2 never queried"; assert s.get("avi-dc2.requests"), "second Avi never queried"; assert s.get("integrations.requests"), "integration templates never queried"' "$STATS"
echo "E2E PASSED"
