"""Dev/rehearsal helpers (run inside the backend container).

    python -m app.devtools webhook [--resolve]   send a signed Grafana test alert to this backend
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import time
import urllib.request

from app.config import get_secrets


def webhook(resolve: bool) -> None:
    body = json.dumps({"alerts": [{
        "status": "resolved" if resolve else "firing", "fingerprint": "devtools-test-1",
        "startsAt": "2026-01-01T00:00:00Z",
        "labels": {"alertname": "TEST spine-202 unreachable", "severity": "critical", "device": "spine-202"},
        "annotations": {"summary": "Synthetic alert from app.devtools (safe to ignore)"}}]}).encode()
    headers = {"Content-Type": "application/json"}
    secret = get_secrets().get("platform", "grafana_webhook_secret")
    if secret:
        ts = str(int(time.time()))
        headers["X-Grafana-Alerting-Signature-Timestamp"] = ts
        headers["X-Grafana-Alerting-Signature"] = hmac.new(secret.encode(), ts.encode() + b":" + body,
                                                           hashlib.sha256).hexdigest()
    req = urllib.request.Request("http://127.0.0.1:8000/api/webhooks/grafana", data=body, headers=headers,
                                 method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        print(r.status, r.read().decode())


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("webhook")
    w.add_argument("--resolve", action="store_true")
    a = ap.parse_args()
    if a.cmd == "webhook":
        webhook(a.resolve)


if __name__ == "__main__":
    main()
