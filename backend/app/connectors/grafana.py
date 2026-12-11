"""Grafana Alerting client (READ-ONLY) + inbound webhook verifier.

Auth: a Grafana service account with the Viewer role and a token stored in
OpenBao `secret/mamba/grafana` (key: token). Webhook HMAC secret lives in
`secret/mamba/platform` (key: grafana_webhook_secret); configure the same
value in the Grafana webhook contact point's "HMAC signature" setting.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass, field
from typing import Any

from app.config import get_secrets, get_settings
from app.connectors import fixtures
from app.connectors.readonly import ReadOnlyClient

SIG_HEADER = "X-Grafana-Alerting-Signature"
TS_HEADER = "X-Grafana-Alerting-Signature-Timestamp"
MAX_SKEW_S = 300


@dataclass
class GrafanaAlert:
    fingerprint: str
    name: str
    severity: str
    state: str
    summary: str
    starts_at: str
    labels: dict[str, str] = field(default_factory=dict)


class GrafanaClient:
    def __init__(self, client: ReadOnlyClient):
        self._c = client

    @classmethod
    def from_settings(cls) -> GrafanaClient:
        s = get_settings()
        if s.demo_mode:
            return cls(ReadOnlyClient("grafana", "https://grafana.demo",
                                      transport=fixtures.mock(fixtures.grafana_handler)))
        tok = get_secrets().read("grafana")["token"]
        return cls(ReadOnlyClient("grafana", s.grafana_url, headers={"Authorization": f"Bearer {tok}"},
                                  verify=s.tls_verify(s.grafana_verify_tls)))

    async def active_alerts(self) -> list[GrafanaAlert]:
        data = await self._c.get_json("/api/alertmanager/grafana/api/v2/alerts",
                                      {"active": "true", "silenced": "false", "inhibited": "false"})
        return [_from_am(a) for a in data]

    async def alert_rules(self) -> list[dict]:
        return await self._c.get_json("/api/v1/provisioning/alert-rules")

    async def aclose(self) -> None:
        await self._c.aclose()


def _from_am(a: dict) -> GrafanaAlert:
    labels = a.get("labels", {})
    return GrafanaAlert(
        fingerprint=a.get("fingerprint", ""), name=labels.get("alertname", ""),
        severity=labels.get("severity", "warning"), state=a.get("status", {}).get("state", ""),
        summary=a.get("annotations", {}).get("summary", ""), starts_at=a.get("startsAt", ""), labels=labels,
    )


def parse_webhook(payload: dict[str, Any]) -> list[GrafanaAlert]:
    """Grafana unified-alerting webhook payload -> alerts."""
    out = []
    for a in payload.get("alerts", []):
        labels = a.get("labels", {})
        out.append(GrafanaAlert(
            fingerprint=a.get("fingerprint", ""), name=labels.get("alertname", ""),
            severity=labels.get("severity", "warning"),
            state="active" if a.get("status") == "firing" else "resolved",
            summary=a.get("annotations", {}).get("summary", "") or a.get("annotations", {}).get("description", ""),
            starts_at=a.get("startsAt", ""), labels=labels,
        ))
    return out


def verify_webhook(body: bytes, headers: dict[str, str], secret: str | None = None) -> bool:
    """Validate Grafana's HMAC-SHA256 webhook signature (optionally timestamped)."""
    secret = secret if secret is not None else get_secrets().get("platform", "grafana_webhook_secret")
    if not secret:
        return get_settings().demo_mode  # demo mode accepts unsigned webhooks
    lower = {k.lower(): v for k, v in headers.items()}
    sig = lower.get(SIG_HEADER.lower(), "")
    ts = lower.get(TS_HEADER.lower())
    if not sig:
        return False
    msg = body
    if ts:
        try:
            if abs(time.time() - int(ts)) > MAX_SKEW_S:
                return False
        except ValueError:
            return False
        msg = ts.encode() + b":" + body
    expected = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
