"""Which release each product runs live, and whether a document is about that release.

Vendor docs come in versions (APIC 6.1 vs 6.0, Avi 31.1 vs 22.1). The Watcher reads what actually runs, read-only:
APIC controller firmware per site, the Avi controller version (/api/initial-data) and vCenter as APIC's VMM domain
reports it. Among results on the same product, docs for the live release lead, and evidence says when a doc
is for another one.

Doc versions come from the page's front matter: `product_id` + `versions` when the pack has them, otherwise parsed
from the free-text `product` and `version` ("6.1(x)", "5.x / 6.x", "4.x-6.x", "31.1", "8.0 (Update 3)").

Live versions are cached (MAMBA_LIVE_VERSIONS_TTL_S, default 30 min) and refreshed in the background, so a
question never waits for them; until the first refresh finishes, results are not reordered.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

log = logging.getLogger("mamba.versions")

# Order matters: the first match wins (AMKO before AKO before Avi, NDO before ACI).
PRODUCTS: list[tuple[str, re.Pattern[str]]] = [
    ("amko", re.compile(r"\bamko\b", re.I)),
    ("ako", re.compile(r"\bako\b|avi kubernetes operator", re.I)),
    ("avi", re.compile(r"\bavi\b|nsx alb|nsx advanced load", re.I)),
    ("ndo", re.compile(r"\bndo\b|nexus dashboard orchestrator|multi-site orchestrator", re.I)),
    ("aci", re.compile(r"\baci\b|\bapic\b", re.I)),
    ("nexus-nxos", re.compile(r"nx-os|nexus 9000|\bnxos\b", re.I)),
    ("catalyst-iosxe", re.compile(r"ios[ -]?xe|catalyst", re.I)),
    ("openshift", re.compile(r"openshift|\bocp\b", re.I)),
    ("vsphere", re.compile(r"vsphere|vcenter|\besxi\b", re.I)),
    ("rfc", re.compile(r"\brfc\b|\bietf\b", re.I)),
]
NAMES = {"aci": "APIC", "avi": "Avi", "vsphere": "vCenter"}
_TRAIN = re.compile(r"(\d+)\.(\d+|x)")
_RANGE = re.compile(r"(\d+)\.x\s*[-–to]+\s*(\d+)\.x")


def product_of(meta: dict[str, Any]) -> str:
    if meta.get("product_id"):
        return str(meta["product_id"]).lower()
    text = f"{meta.get('product', '')} {meta.get('vendor', '')}"
    return next((pid for pid, rx in PRODUCTS if rx.search(text)), "")


def trains(text: str) -> set[str]:
    """Release trains named in a version string: "6.1(x)" -> {6.1}, "5.x / 6.x" -> {5, 6}, "4.x-6.x" -> {4, 5, 6}."""
    out: set[str] = set()
    for lo, hi in _RANGE.findall(text):
        out |= {str(m) for m in range(int(lo), int(hi) + 1)}
    text = _RANGE.sub(" ", text)
    for major, minor in _TRAIN.findall(text):
        out.add(major if minor == "x" else f"{major}.{minor}")
    return out


def doc_trains(meta: dict[str, Any]) -> set[str]:
    v = meta.get("versions")
    if isinstance(v, list):
        return {str(x) for x in v if str(x)}
    if isinstance(v, str) and v:
        return {x.strip() for x in v.split(",") if x.strip()}
    return set() if product_of(meta) == "rfc" else trains(str(meta.get("version", "")))


def live_train(version: str) -> str:
    """'6.0(7e)' -> '6.0', '22.1.6' -> '22.1', 'VMware vCenter Server 8.0.2' -> '8.0'."""
    m = re.search(r"(\d+)\.(\d+)", version)
    return f"{m.group(1)}.{m.group(2)}" if m else ""


def fits(doc: set[str], live: set[str]) -> bool | None:
    """True: the doc covers a live release. False: it is for others only. None: can't tell."""
    if not doc or not live:
        return None
    return any(lv == d or lv.startswith(d + ".") for lv in live for d in doc)


# ------------------------------------------------------------------ live --- #
_cache: dict[str, Any] = {"at": 0.0, "live": {}, "raw": {}}
_refreshing: asyncio.Task | None = None


async def read_live() -> tuple[dict[str, set[str]], dict[str, list[str]]]:
    """One read-only pass: {product: {train}} and {product: ["DC1 6.0(7e)", ...]} for display."""
    from app import integrations
    from app.connectors.aci_apic import ApicFabric
    from app.connectors.avi_lb import AviClient

    live: dict[str, set[str]] = {}
    raw: dict[str, list[str]] = {}

    def add(pid: str, label: str, version: str) -> None:
        t = live_train(version)
        if t:
            live.setdefault(pid, set()).add(t)
            raw.setdefault(pid, [])
            if f"{label} {version}".strip() not in raw[pid]:
                raw[pid].append(f"{label} {version}".strip())

    off = integrations.disabled()
    if "aci" not in off:
        apic = ApicFabric.from_settings()
        try:
            for n in await apic.fabric_nodes():
                if n.get("role") == "controller":
                    add("aci", n.get("site", ""), n.get("version", ""))
            if "vmware" not in off:
                for c in (await apic.vmm()).get("controllers", []):
                    add("vsphere", c.get("site", ""), c.get("version", ""))
        except Exception as exc:  # one system down must not stop the others
            log.info("live versions: APIC unreadable: %s", exc)
        finally:
            await apic.aclose()
    if "avi" not in off:
        avi = AviClient.from_settings()
        try:
            for site, v in (await avi.versions()).items():
                add("avi", site if len(avi.clients) > 1 else "", v)
        except Exception as exc:
            log.info("live versions: Avi unreadable: %s", exc)
        finally:
            await avi.aclose()
    return live, raw


async def _refresh() -> None:
    try:
        live, raw = await read_live()
        _cache.update(at=time.monotonic(), live=live, raw=raw)
    except Exception as exc:
        log.info("live versions refresh failed: %s", exc)
        _cache["at"] = time.monotonic()  # don't hammer a failing system; try again after the TTL


def cached(refresh: bool = True) -> tuple[dict[str, set[str]], dict[str, list[str]]]:
    """The last known live versions, never waiting. Starts a background refresh when they are old."""
    global _refreshing
    from app.config import get_settings

    ttl = get_settings().live_versions_ttl_s
    if refresh and ttl > 0 and time.monotonic() - _cache["at"] > ttl and (_refreshing is None or _refreshing.done()):
        try:
            _refreshing = asyncio.get_running_loop().create_task(_refresh())
        except RuntimeError:
            pass
    return _cache["live"], _cache["raw"]


async def warm() -> None:
    """Refresh now and wait (worker start, tests)."""
    await _refresh()


def rerank(hits: list, live: dict[str, set[str]]) -> list:
    """Among hits on the same product, docs for the live release come before docs for another release (they
    trade places; other hits keep theirs, so a relevant doc is never pushed out just for its version). Each hit
    with a known fit gets meta `version_fit`: "matches live" or "live APIC runs 6.0"."""
    groups: dict[str, list[int]] = {}
    fit: dict[int, bool] = {}
    for i, h in enumerate(hits):
        pid = product_of(h.meta)
        f = fits(doc_trains(h.meta), live.get(pid, set()))
        if f is None:
            continue
        h.meta = {**h.meta, "version_fit": "matches live" if f else
                  f"live {NAMES.get(pid, pid)} runs {', '.join(sorted(live[pid]))}"}
        groups.setdefault(pid, []).append(i)
        fit[i] = f
    out = list(hits)
    for idx in groups.values():
        ordered = sorted(idx, key=lambda i: not fit[i])  # stable: matches first, each side in rank order
        for slot, i in zip(idx, ordered, strict=True):
            out[slot] = hits[i]
    return out
