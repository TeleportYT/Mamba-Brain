"""The import folder: on-prem data brought into the closed network and taught to The Watcher.

Copy a team's documents, device configs, CSV/Excel/JSON/YAML exports, XML and logs into the server's `./imports`
folder (mounted read-only at MAMBA_IMPORT_DIR, default /imports). The sync job indexes it with the share every
MAMBA_SMB_INDEX_MINUTES, or run `python -m app.ingest` to check and index it now.

Scope: a `_mamba.yaml` in any folder labels every file under it (sub-folders inherit and may override):

    site: DC1
    environment: PROD-A
    tenant: ORION
    network: pay-vrf
    application: card-switch
    owner: storage team
    tags: [pci, tier1]

The label is stored on every chunk, shown with the citation and written into the chunk's text, so keyword search
finds a file by its tenant or environment even when the file itself never names it. A Markdown page can carry
the same keys in its front matter.

Secrets in configs and exports are blanked before indexing (app.ingestion.redact). Nothing in this folder is
ever written to, and none of it is in git (/imports is git-ignored).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

from app.config import get_settings
from app.ingestion.data_parsers import DATA
from app.ingestion.glossary import NAMES as GLOSSARY_NAMES
from app.ingestion.parsers import SUPPORTED

log = logging.getLogger("mamba.imports")
SCOPE_FILE = "_mamba.yaml"
SCOPE_KEYS = ("site", "environment", "tenant", "network", "application", "owner", "tags")
FORMATS = SUPPORTED | DATA
MAX_DATA_BYTES = 40 * 1024 * 1024  # a bigger export or log is skipped (split it, or keep its recent part)


def _clean(d: dict) -> dict[str, str]:
    out = {}
    for k in SCOPE_KEYS:
        v = d.get(k)
        if v in (None, "", []):
            continue
        out[k] = ", ".join(map(str, v)) if isinstance(v, list) else str(v).strip()
    return out


@lru_cache(maxsize=4096)
def _read_scope(path: str, mtime: float) -> tuple[dict[str, str], str]:
    """One `_mamba.yaml`: its scope keys, and an error ("" if fine). Cached per file version."""
    import yaml

    try:
        d = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        return {}, f"unreadable ({type(exc).__name__})"
    if not isinstance(d, dict):
        return {}, "not a mapping of key: value"
    unknown = sorted(set(map(str, d)) - set(SCOPE_KEYS) - {"description", "notes"})
    return _clean(d), (f"unknown keys ignored: {', '.join(unknown)}" if unknown else "")


class ImportSource:
    """The import folder, read-only: documents and data files, each with its folder's scope."""

    def __init__(self, root: Path):
        self.root = root

    def walk(self) -> Iterator:
        from datetime import UTC, datetime

        from app.ingestion.smb_watcher import FileInfo

        for p in sorted(self.root.rglob("*")):
            try:
                rel = p.relative_to(self.root)
                if any(part.startswith((".", "~$")) for part in rel.parts) or not p.is_file():
                    continue
                if p.name == SCOPE_FILE or p.suffix.lower() not in FORMATS and p.name.lower() not in GLOSSARY_NAMES:
                    continue
                st = p.stat()
                if p.suffix.lower() in DATA and st.st_size > MAX_DATA_BYTES:
                    log.warning("skipped %s: %d MB is over the %d MB data-file limit", rel,
                                st.st_size >> 20, MAX_DATA_BYTES >> 20)
                    continue
                yield FileInfo(str(p), st.st_size, datetime.fromtimestamp(st.st_mtime, UTC))
            except OSError as exc:
                log.warning("skipped %s: %s", p, exc)

    def read(self, path: str) -> bytes:
        return Path(path).read_bytes()

    def _scope_files(self, path: str) -> list[Path]:
        p = Path(path).parent
        chain = []
        while True:
            chain.append(p / SCOPE_FILE)
            if p == self.root or self.root not in p.parents:
                break
            p = p.parent
        return [f for f in reversed(chain) if f.is_file()]  # outermost first, so inner folders override

    def scope(self, path: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for f in self._scope_files(path):
            out.update(_read_scope(str(f), f.stat().st_mtime)[0])
        return out

    def scope_mtime(self, path: str) -> float:
        from app.ingestion import glossary

        return max([f.stat().st_mtime for f in self._scope_files(path)] + [glossary.mtime()])

    def is_data(self, path: str) -> bool:
        return Path(path).suffix.lower() in DATA


def import_source() -> ImportSource | None:
    root = Path(get_settings().import_dir)
    try:
        return ImportSource(root) if root.is_dir() and any(root.iterdir()) else None
    except OSError:
        return None


def scope_line(meta: dict) -> str:
    """`[scope] tenant: ORION; environment: PROD-A`: written into each scoped chunk's text for keyword search and
    shown to the model with the passage."""
    parts = [f"{k}: {meta[k]}" for k in SCOPE_KEYS if meta.get(k)]
    return f"[scope] {'; '.join(parts)}" if parts else ""
