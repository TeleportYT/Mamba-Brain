"""STRICTLY READ-ONLY infrastructure clients.

Rules enforced here (and by tests/test_readonly.py):
  * Every outbound request goes through `ReadOnlyClient`, which exposes only
    `get_json()` / `get_paged()` and sits on a transport that refuses any HTTP
    method other than GET before a socket is opened.
  * No module in this package may call post/put/patch/delete or build a
    non-GET request. A static test scans the source for this.
  * Auth flows that would need a POST login are avoided: APIC uses X.509
    request signing, Avi uses HTTP Basic on each GET, Grafana uses a Viewer
    service-account token.
  * The service accounts behind them are read-only on the device side too.
"""

from app.connectors.readonly import ReadOnlyClient, ReadOnlyViolation  # noqa: F401
