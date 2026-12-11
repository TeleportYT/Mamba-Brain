"""Real connectors + real auth against the HTTP simulator (the off-site stand-in for APIC/Avi/Grafana)."""

import asyncio
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from app import selfcheck
from app.connectors.aci_apic import ApicClient, ApicSignatureAuth
from app.connectors.avi_lb import AviClient
from app.connectors.grafana import GrafanaClient
from app.connectors.readonly import ReadOnlyClient
from app.sim import STATS, apps_from_creds, generate_creds


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    creds = generate_creds(Path(tmp_path_factory.mktemp("sim")))
    apps = apps_from_creds(creds)
    ports, servers = [], []
    for app in apps:
        port = _free_port()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        threading.Thread(target=srv.run, daemon=True).start()
        ports.append(port)
        servers.append(srv)
    while not all(s.started for s in servers):
        time.sleep(0.05)
    yield creds, dict(zip(("apic", "avi", "grafana"), ports, strict=True))
    for s in servers:
        s.should_exit = True


def apic(creds, port, key=None):
    a = creds["apic"]
    auth = ApicSignatureAuth(a["username"], a["cert_name"], key or a["private_key_pem"])
    return ApicClient(ReadOnlyClient("apic", f"http://127.0.0.1:{port}", auth=auth))


def avi(creds, port, password=None):
    return AviClient(ReadOnlyClient("avi", f"http://127.0.0.1:{port}", headers={"X-Avi-Version": "22.1.6"},
                                    auth=(creds["avi"]["username"], password or creds["avi"]["password"])))


def grafana(creds, port, token=None):
    return GrafanaClient(ReadOnlyClient("grafana", f"http://127.0.0.1:{port}",
                                        headers={"Authorization": f"Bearer {token or creds['grafana']['token']}"}))


async def test_apic_signed_requests(sim):
    creds, ports = sim
    c = apic(creds, ports["apic"])
    faults = await c.faults()
    contracts = await c.contracts()
    await c.aclose()
    assert any(f.code == "F0532" for f in faults)
    assert {x.name for x in contracts} >= {"C_WEB_TO_APP", "C_ANY_ANY_OLD"}


async def test_apic_rejects_wrong_key(sim):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    creds, ports = sim
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    c = apic(creds, ports["apic"], key=other)
    with pytest.raises(httpx.HTTPStatusError) as e:
        await c.faults()
    await c.aclose()
    assert e.value.response.status_code == 403


async def test_avi_pagination_and_auth(sim):
    creds, ports = sim
    c = avi(creds, ports["avi"])
    vss = await c.virtual_services()  # 3 VS, sim pages by 2 -> follows absolute `next`
    certs = await c.certificates()
    await c.aclose()
    assert [v.name for v in vss] == ["vs-shop-web", "vs-payments", "vs-intranet"]
    assert len(certs) == 3
    bad = avi(creds, ports["avi"], password="wrong")
    with pytest.raises(httpx.HTTPStatusError):
        await bad.pools()
    await bad.aclose()


async def test_grafana_token(sim):
    creds, ports = sim
    c = grafana(creds, ports["grafana"])
    assert len(await c.active_alerts()) == 3
    await c.aclose()
    bad = grafana(creds, ports["grafana"], token="nope")
    with pytest.raises(httpx.HTTPStatusError):
        await bad.active_alerts()
    await bad.aclose()


async def test_selfcheck_proves_read_only(sim):
    creds, ports = sim
    r_apic = await selfcheck.check_apic(apic(creds, ports["apic"]), creds["apic"]["username"])
    r_avi = await selfcheck.check_avi(avi(creds, ports["avi"]), creds["avi"]["username"])
    r_graf = await selfcheck.check_grafana(grafana(creds, ports["grafana"]))
    assert [r_apic[0], r_avi[0], r_graf[0]] == ["PASS", "PASS", "PASS"], (r_apic, r_avi, r_graf)


async def test_tripwire_counts_writes_and_connectors_never_write(sim):
    creds, ports = sim
    assert STATS["apic.writes"] == STATS["avi.writes"] == STATS["grafana.writes"] == 0
    async with httpx.AsyncClient() as raw:  # deliberately NOT a Mamba connector
        r = await raw.post(f"http://127.0.0.1:{ports['apic']}/api/mo/uni/tn-PROD.json", content=b"{}")
    assert r.status_code == 405 and STATS["apic.writes"] == 1
    STATS["apic.writes"] = 0
    await asyncio.sleep(0)
