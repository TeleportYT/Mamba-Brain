"""A Confluence Server / Data Center simulator (REST, read-only), for the Confluence knowledge source.

Synthetic spaces and pages written by hand (no real data), in Confluence storage format with the macros real
pages use: info/warning panels, expand, code blocks, tables, task lists, images and attachments (which must be
left out). Paging is small on purpose (limit is capped at 2) so the client's paging is always exercised.

Auth: `Authorization: Bearer <token>` (personal access token) or Basic user:password. Any non-GET is refused
and counted (STATS["confluence.writes"] must stay 0).

In the simulator container it listens on :8448 (python -m app.sim serve). Tests use `transport(...)` in-process.
"""

from __future__ import annotations

import base64
import copy
from typing import Any

import httpx

from app.sim import STATS

PAGE_CAP = 2
TOKEN = "sim-confluence-pat"  # leakcheck: allow
USER, PASSWORD = "mamba-ro", "sim-confluence-password"  # leakcheck: allow

SPACES = [
    {"key": "NET", "name": "Network Engineering", "type": "global"},
    {"key": "OPS", "name": "L3 Operations", "type": "global"},
    {"key": "HR", "name": "Human Resources", "type": "global"},  # not chosen in tests: must not be read
]

_PAGES: list[dict[str, Any]] = [
    {"id": "1001", "space": "NET", "title": "Border leaf design", "version": 3, "when": "2026-11-02T09:15:00.000+02:00",
     "ancestors": ["Network Engineering Home"],
     "body": """<p>Border leaves <strong>node-201</strong> and <strong>node-202</strong> carry every L3Out.</p>
<ac:structured-macro ac:name="info"><ac:parameter ac:name="title">Why two</ac:parameter><ac:rich-text-body>
<p>Each VRF peers from both border leaves so one can be upgraded at a time.</p></ac:rich-text-body>
</ac:structured-macro>
<h2>BGP</h2><p>eBGP to the firewalls, AS 65010 on the fabric side.</p>
<table><tbody><tr><th>Leaf</th><th>Peer</th><th>AS</th></tr>
<tr><td>node-201</td><td>fw-edge-a</td><td>65020</td></tr><tr><td>node-202</td><td>fw-edge-b</td><td>65020</td></tr>
</tbody></table>
<ac:image><ri:attachment ri:filename="topology.png" /></ac:image>
<h2>Rollback</h2>
<ac:structured-macro ac:name="code"><ac:parameter ac:name="language">bash</ac:parameter>
<ac:plain-text-body><![CDATA[show bgp ipv4 unicast summary vrf PROD-A
clear bgp ipv4 unicast 10.20.0.1 soft]]></ac:plain-text-body></ac:structured-macro>"""},
    {"id": "1002", "space": "NET", "title": "Naming standard", "version": 1, "when": "2026-06-10T12:00:00.000+03:00",
     "ancestors": ["Network Engineering Home"],
     "body": "<p>EPG names are <code>epg-&lt;app&gt;-&lt;tier&gt;</code>; "
             "bridge domains <code>bd-&lt;vrf&gt;-&lt;n&gt;</code>.</p>"},
    {"id": "2001", "space": "OPS", "title": "Pool member down runbook", "version": 7,
     "when": "2026-12-01T08:00:00.000+02:00", "ancestors": ["L3 Operations", "Runbooks"],
     "body": """<ac:structured-macro ac:name="warning"><ac:rich-text-body><p>Never disable the pool itself.</p>
</ac:rich-text-body></ac:structured-macro>
<ol><li>Check the member's health monitor in Avi.</li><li>Check the server's EPG for faults.</li></ol>
<ac:task-list><ac:task><ac:task-body>Tell the application owner</ac:task-body></ac:task></ac:task-list>
<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Known causes</ac:parameter>
<ac:rich-text-body><p>An expired certificate on the member, or a moved VM (check the VMM domain).</p>
</ac:rich-text-body></ac:structured-macro>"""},
    {"id": "3001", "space": "HR", "title": "Salary bands", "version": 2, "when": "2026-01-01T00:00:00.000+02:00",
     "ancestors": [], "body": "<p>Confidential: not network knowledge.</p>"},
]


class SimConfluence:
    """Mutable so a test can edit a page (new version) or delete one."""

    def __init__(self):
        self.pages = copy.deepcopy(_PAGES)
        self.fail_spaces: set[str] = set()

    def edit(self, page_id: str, body: str) -> None:
        p = self._page(page_id)
        p["body"], p["version"] = body, p["version"] + 1
        p["when"] = "2026-12-15T10:00:00.000+02:00"

    def remove(self, page_id: str) -> None:
        self.pages = [p for p in self.pages if p["id"] != page_id]

    def _page(self, page_id: str) -> dict[str, Any]:
        return next(p for p in self.pages if p["id"] == page_id)

    def _authorized(self, h: str) -> bool:
        if h == f"Bearer {TOKEN}":
            return True
        if h.startswith("Basic "):
            try:
                return base64.b64decode(h[6:]).decode() == f"{USER}:{PASSWORD}"
            except Exception:
                return False
        return False

    def handle(self, request: httpx.Request) -> httpx.Response:
        STATS["confluence.requests"] += 1
        if request.method != "GET":
            STATS["confluence.writes"] += 1
            return httpx.Response(405, json={"message": "simulator: read-only"})
        if not self._authorized(request.headers.get("authorization", "")):
            STATS["confluence.auth_fail"] += 1
            return httpx.Response(401, json={"statusCode": 401, "message": "not authorized"})
        path = request.url.path
        for prefix in ("/confluence",):  # served with or without a context path
            if path.startswith(prefix + "/rest/"):
                path = path[len(prefix):]
        q = request.url.params
        start = int(q.get("start", 0))
        limit = min(int(q.get("limit", 25)), PAGE_CAP)
        if path == "/rest/api/space":
            return self._page_of([dict(s) for s in SPACES], start, limit)
        if path == "/rest/api/content":
            key = q.get("spaceKey", "")
            if key in self.fail_spaces:
                return httpx.Response(500, json={"message": "simulated failure"})
            items = [{"id": p["id"], "type": "page", "status": "current", "title": p["title"],
                      "version": {"number": p["version"], "when": p["when"]}}
                     for p in self.pages if p["space"] == key]
            return self._page_of(items, start, limit)
        if path.startswith("/rest/api/content/"):
            pid = path.rsplit("/", 1)[-1]
            try:
                p = self._page(pid)
            except StopIteration:
                return httpx.Response(404, json={"message": "no content with the given id"})
            sp = next(s for s in SPACES if s["key"] == p["space"])
            return httpx.Response(200, json={
                "id": p["id"], "type": "page", "title": p["title"], "space": sp,
                "version": {"number": p["version"], "when": p["when"]},
                "ancestors": [{"title": a} for a in p["ancestors"]],
                "body": {"storage": {"value": p["body"], "representation": "storage"}}})
        return httpx.Response(404, json={"message": "not found"})

    @staticmethod
    def _page_of(items: list, start: int, limit: int) -> httpx.Response:
        chunk = items[start:start + limit]
        links = {"next": "/rest/api/next"} if start + limit < len(items) else {}
        return httpx.Response(200, json={"results": chunk, "start": start, "limit": limit, "size": len(chunk),
                                         "_links": links})


def transport(sim: SimConfluence | None = None) -> httpx.MockTransport:
    sim = sim or SimConfluence()
    return httpx.MockTransport(sim.handle)
