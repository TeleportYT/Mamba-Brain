"""python -m app.sim serve|seed"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path

import uvicorn

from app.sim import apps_from_creds, generate_creds, second_apic_from_creds, second_avi_from_creds

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


async def serve(data_dir: Path, cert: str | None, key: str | None) -> None:
    creds = generate_creds(data_dir)
    apic, avi, grafana = apps_from_creds(creds)
    apic2 = second_apic_from_creds(creds)
    avi2 = second_avi_from_creds(creds)
    from app.sim import make_confluence, make_integrations

    ext = make_integrations()
    wiki = make_confluence()
    tls = {"ssl_certfile": cert, "ssl_keyfile": key} if cert and key and Path(cert).is_file() else {}
    servers = [uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning", **tls))
               for app, port in ((apic, 8443), (avi, 8444), (grafana, 8445), (apic2, 8446), (ext, 8447),
                                             (wiki, 8448), (avi2, 8449))]
    logging.getLogger("mamba.sim").info(
        "simulator up: apic DC1 :8443, avi :8444, grafana :8445, apic DC2 :8446, integrations :8447, "
        "confluence :8448, avi DC2 (31.1.1) :8449 (tls=%s)",
        bool(tls))
    await asyncio.gather(*(s.serve() for s in servers))


def seed(data_dir: Path, bao_keys: Path) -> None:
    """Write the simulated read-only creds into OpenBao, like an admin would for real ones."""
    import hvac

    creds = generate_creds(data_dir)
    root = next(line.split(": ", 1)[1].strip() for line in bao_keys.read_text().splitlines()
                if line.startswith("Initial Root Token"))
    c = hvac.Client(url=os.environ.get("BAO_ADDR", "http://openbao:8200"), token=root)
    a = creds["apic"]
    c.secrets.kv.v2.create_or_update_secret("mamba/apic", mount_point="secret", secret={
        "username": a["username"], "cert_name": a["cert_name"], "private_key_pem": a["private_key_pem"]})
    c.secrets.kv.v2.create_or_update_secret("mamba/avi", mount_point="secret", secret=creds["avi"])
    c.secrets.kv.v2.create_or_update_secret("mamba/grafana", mount_point="secret", secret=creds["grafana"])
    if os.geteuid() == 0:  # hand the creds to the unprivileged simulator user
        for f in [data_dir, *data_dir.iterdir()]:
            os.chown(f, 10001, 10001)
    print("[sim-seed] simulated read-only credentials loaded into OpenBao")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["serve", "seed"])
    ap.add_argument("--data", default=os.environ.get("SIM_DATA", "/sim-data"))
    ap.add_argument("--cert", default=os.environ.get("SIM_TLS_CERT", "/certs/server.crt"))
    ap.add_argument("--key", default=os.environ.get("SIM_TLS_KEY", "/certs/server.key"))
    ap.add_argument("--bao-keys", default="/keys/init.txt")
    a = ap.parse_args()
    if a.cmd == "serve":
        asyncio.run(serve(Path(a.data), a.cert, a.key))
    else:
        seed(Path(a.data), Path(a.bao_keys))


if __name__ == "__main__":
    main()
