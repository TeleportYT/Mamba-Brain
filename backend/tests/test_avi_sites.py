"""Several Avi controllers on different releases.

A controller refuses an X-Avi-Version newer than itself, so one fixed MAMBA_AVI_API_VERSION can't fit a 22.1
controller and a 31.1 controller at once. Each controller's version is detected and sent back to it.
"""

import httpx
import pytest

from app.connectors import avi_lb, fixtures
from app.connectors.avi_lb import AviClient, AviFleet, api_version_for
from app.connectors.readonly import ReadOnlyClient


@pytest.fixture(autouse=True)
def _fresh_cache():
    avi_lb._DETECTED.clear()
    yield
    avi_lb._DETECTED.clear()


def _client(site: str, version: str, tag: str = "", *, fixed: str = "", fallback: str = "22.1.6",
            handler=None) -> AviClient:
    url = f"https://{site.lower()}.avi"
    headers = {"X-Avi-Tenant": "*", **({"X-Avi-Version": fixed} if fixed else {})}
    rc = ReadOnlyClient("avi", url, headers=headers,
                        transport=fixtures.mock(handler or fixtures.avi_handler_for(version, tag)))
    c = AviClient(rc, site, auto_version="" if fixed else fallback, url=url)
    c.api_version = fixed
    return c


def test_api_version_from_controller_version():
    assert api_version_for("22.1.6", "x") == "22.1.6"
    assert api_version_for("30.2.1-2p1", "x") == "30.2.1"
    assert api_version_for("", "22.1.6") == "22.1.6"


async def test_each_controller_gets_its_own_version():
    old, new = _client("DC1", "22.1.6"), _client("DC2", "31.1.1", "dc2")
    fleet = AviFleet([old, new], multi=True)
    vss = await fleet.virtual_services()
    assert old.api_version == "22.1.6" and new.api_version == "31.1.1"
    assert {v.site for v in vss} == {"DC1", "DC2"}
    assert any(v.name.startswith("dc2-") and v.site == "DC2" for v in vss)
    pools = await fleet.pools()
    assert all(p.members for p in pools if p.name.endswith("pool-payments"))  # members per controller (F6 fix)
    assert await fleet.versions() == {"DC1": "22.1.6", "DC2": "31.1.1"}
    assert not fleet.errors


async def test_a_fixed_newer_version_is_refused_by_an_older_controller():
    """Why one install-wide version could not work: 31.1.1 sent to a 22.1.6 controller."""
    c = _client("DC1", "22.1.6", fixed="31.1.1")
    with pytest.raises(httpx.HTTPStatusError) as e:
        await c.virtual_services()
    assert e.value.response.status_code == 400


async def test_version_pinned_on_the_sites_page_is_kept():
    c = _client("DC1", "31.1.1", fixed="22.1.6")
    await c.virtual_services()
    assert c.api_version == "22.1.6"


async def test_detection_failure_falls_back_to_the_setting():
    inner = fixtures.avi_handler_for("22.1.6")

    def no_initial_data(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/initial-data":
            return httpx.Response(403, json={"error": "forbidden"})
        return inner(request)

    c = _client("DC1", "22.1.6", handler=no_initial_data, fallback="22.1.6")
    assert len(await c.virtual_services()) == 3
    assert c.api_version == "22.1.6"


async def test_detected_version_is_cached_per_controller():
    calls = {"n": 0}
    inner = fixtures.avi_handler_for("31.1.1")

    def counting(request: httpx.Request) -> httpx.Response:
        calls["n"] += request.url.path == "/api/initial-data"
        return inner(request)

    for _ in range(3):
        await _client("DC9", "31.1.1", handler=counting).certificates()
    assert calls["n"] == 1


async def test_insights_sample_each_controller():
    from app.connectors.aci_apic import ApicFabric
    from app.engine.insights import sample

    fleet = AviFleet([_client("DC1", "22.1.6"), _client("DC2", "31.1.1", "dc2")], multi=True)
    samples = await sample(ApicFabric([]), fleet)
    scopes = {s.scope for s in samples if s.metric == "avi.vs_down"}
    assert scopes == {"DC1", "DC2"}


def test_audit_labels_avi_findings_with_the_controller():
    from app.engine import nightly_audit as na

    snap = {"certs": {"c1": {"name": "shop", "cn": "shop", "days_left": 3, "site": "DC2"}},
            "pools": {"p1": {"name": "pool-a", "members": ["10.0.0.1"], "members_enabled": 1, "site": "DC2"}},
            "vs": {"v1": {"name": "vs-a", "vip": "", "pool_ref": "/api/pool/p1", "site": "DC2"}}}
    assert na.check_cert_expiry(snap, 45)[0].title.startswith("[DC2] ")
    f = na.check_single_member_pools(snap)[0]
    assert f.title.startswith("[DC2] ") and "vs-a" in f.detail
    # adding the label to an older snapshot is not drift
    prev = {"bds": {}, "contracts": {}, "pools": {"p1": {"name": "pool-a", "members": ["10.0.0.1"],
                                                          "members_enabled": 1}}}
    assert na.check_drift(prev, {**snap, "bds": {}, "contracts": {}, "taken_at": "2026-12-15T02:00"}) == []
