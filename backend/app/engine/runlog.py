"""What each job run did and found, kept per run so the Jobs panel can show it.

A job body calls `rec()` to note the steps it performed and the findings it produced; `run_job` and
`run_check` open a Recorder around the body and save it as a `JobRun` row. Outside a run (tests, the
API calling an engine directly) `rec()` hands back a throwaway Recorder, so engines never need to
know whether anyone is listening. Read-only: recording a run never touches the fabric.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

MAX_FINDINGS = 300  # per run; the rest are counted, not stored
SITE_IN_TITLE = re.compile(r"^\[([^\]]+)\]\s*")

TRIGGERS = {
    "schedule": "On its schedule",
    "team": "Team schedule",
    "run_now": "Run now",
    "startup": "Worker start",
}


@dataclass
class Recorder:
    steps: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    dropped: int = 0

    def step(self, name: str, detail: str = "", *, count: int | None = None, ok: bool = True,
             ms: int | None = None) -> None:
        self.steps.append({"name": name, "detail": detail, "count": count, "ok": ok, "ms": ms})

    @contextmanager
    def timed(self, name: str, detail: str = "") -> Iterator[dict[str, Any]]:
        """`with rec().timed("Check certificates") as st: st["count"] = len(found)`; a raise marks it failed."""
        st: dict[str, Any] = {"name": name, "detail": detail, "count": None, "ok": True, "ms": None}
        t0 = time.perf_counter()
        try:
            yield st
        except Exception as exc:
            st["ok"], st["detail"] = False, f"{type(exc).__name__}: {exc}"[:300]
            raise
        finally:
            st["ms"] = int((time.perf_counter() - t0) * 1000)
            self.steps.append(st)

    def finding(self, *, severity: str, title: str, object: str = "", site: str = "", category: str = "",
                change: str = "", detail: str = "", evidence: dict[str, Any] | None = None,
                link: dict[str, Any] | None = None) -> None:
        if len(self.findings) >= MAX_FINDINGS:
            self.dropped += 1
            return
        if not site:
            m = SITE_IN_TITLE.match(title)
            site = m.group(1) if m else str((evidence or {}).get("site") or "")
        self.findings.append({
            "severity": str(severity), "title": title, "object": object, "site": site, "category": category,
            "change": change, "detail": detail[:600], "evidence": _small(evidence or {}), "link": link,
        })


_current: ContextVar[Recorder | None] = ContextVar("mamba_run", default=None)


def rec() -> Recorder:
    return _current.get() or Recorder()


@contextmanager
def recording() -> Iterator[Recorder]:
    r = Recorder()
    token = _current.set(r)
    try:
        yield r
    finally:
        _current.reset(token)


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _small(v: Any, depth: int = 0) -> Any:
    """Evidence is for a person to read: keep it JSON-safe and bounded (a node list can be huge)."""
    from datetime import datetime

    if isinstance(v, dict):
        items = list(v.items())[:30]
        return {str(k): _small(x, depth + 1) for k, x in items} if depth < 3 else f"{{{len(v)} fields}}"
    if isinstance(v, (list, tuple, set)):
        v = list(v)
        out = [_small(x, depth + 1) for x in v[:20]]
        return out + [f"… {len(v) - 20} more"] if len(v) > 20 else out
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, str):
        return v[:500]
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    return str(v)[:200]
