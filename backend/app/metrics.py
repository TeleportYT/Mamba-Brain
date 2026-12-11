"""Local usage metrics: questions per day, answer latency, failures, feedback, tools. Nothing leaves the host.

Every answer (chat UI, MCP `ask_the_watcher`, read-only tasks) writes one AnswerMetric row without the
question or answer text. `GET /api/metrics/usage` and `python -m app.metrics` summarise them for the team
and for management.

    docker compose exec backend python -m app.metrics --days 30
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.models import AnswerFeedback, AnswerMetric, utcnow

log = logging.getLogger("mamba.metrics")


async def record(session: AsyncSession, reasoner: Any, *, source: str, username: str, started: float,
                 turn_id: int | None = None, error: str = "", language: str = "") -> None:
    """Store one answer's numbers. Never raises: metrics must not break an answer."""
    try:
        timing = getattr(reasoner, "timing", {}) or {}
        tools = sorted({t.get("tool") for t in getattr(reasoner, "trace", []) if isinstance(t, dict) and t.get("tool")})
        session.add(AnswerMetric(
            source=source, username=username, turn_id=turn_id, mode=getattr(reasoner, "mode", "") or "guided",
            total_s=round(time.monotonic() - started, 2), first_words_s=timing.get("first_words_s"),
            model_rounds=len(timing.get("rounds", [])), tools=tools, retries=int(timing.get("retries", 0) or 0),
            context_chars=int(getattr(reasoner, "context_used", 0) or 0), failed=bool(error), error=error[:300],
            language=language))
        await session.commit()
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("could not record answer metric: %s", exc)
        await session.rollback()


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(round(p * (len(v) - 1))))], 1)


async def usage(session: AsyncSession, days: int = 30, per_user: bool = False) -> dict[str, Any]:
    tz = ZoneInfo(get_settings().tz)
    since = utcnow() - timedelta(days=days)
    rows = (await session.exec(select(AnswerMetric).where(AnswerMetric.created_at >= since))).all()
    fb = (await session.exec(select(AnswerFeedback).where(AnswerFeedback.updated_at >= since))).all()

    def day(dt) -> str:
        if dt.tzinfo is None:
            from datetime import UTC
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(tz).date().isoformat()

    daily: dict[str, dict[str, Any]] = defaultdict(lambda: {"questions": 0, "failed": 0, "users": set(),
                                                            "latency": [], "up": 0, "down": 0})
    for r in rows:
        d = daily[day(r.created_at)]
        d["questions"] += 1
        d["failed"] += r.failed
        d["users"].add(r.username)
        if not r.failed:
            d["latency"].append(r.total_s)
    for f in fb:
        daily[day(f.updated_at)]["up" if f.rating > 0 else "down"] += 1
    series = [{"day": k, "questions": v["questions"], "users": len(v["users"]), "failed": v["failed"],
               "median_s": round(median(v["latency"]), 1) if v["latency"] else None, "up": v["up"], "down": v["down"]}
              for k, v in sorted(daily.items())]

    ok = [r for r in rows if not r.failed]
    total = [r.total_s for r in ok]
    first = [r.first_words_s for r in ok if r.first_words_s is not None]
    tools = Counter(t for r in rows for t in (r.tools or []))
    up = sum(f.rating > 0 for f in fb)
    out: dict[str, Any] = {
        "days": days, "tz": str(tz),
        "questions": len(rows), "users": len({r.username for r in rows}),
        "failed": sum(r.failed for r in rows),
        "failure_rate": round(sum(r.failed for r in rows) / len(rows), 3) if rows else None,
        "latency_s": {"median": round(median(total), 1) if total else None, "p90": _pct(total, 0.9),
                      "first_words_median": round(median(first), 1) if first else None},
        "under_30s": round(sum(t < 30 for t in total) / len(total), 3) if total else None,
        "by_source": dict(Counter(r.source for r in rows)),
        "by_mode": dict(Counter(r.mode for r in rows)),
        "retries": sum(r.retries for r in rows),
        "tools": dict(tools.most_common()),
        "feedback": {"up": up, "down": len(fb) - up, "rated_share": round(len(fb) / len(rows), 3) if rows else None,
                     "satisfaction": round(up / len(fb), 3) if fb else None},
        "errors": dict(Counter((r.error.split(":", 1)[0] or "error") for r in rows if r.failed).most_common(5)),
        "daily": series,
    }
    if per_user:
        users: dict[str, dict[str, Any]] = defaultdict(lambda: {"questions": 0, "failed": 0})
        for r in rows:
            users[r.username]["questions"] += 1
            users[r.username]["failed"] += r.failed
        out["by_user"] = dict(sorted(users.items(), key=lambda kv: -kv[1]["questions"]))
    return out


def _print(u: dict[str, Any]) -> None:
    lat = u["latency_s"]
    print(f"The Watcher usage, last {u['days']} days ({u['tz']})")
    print(f"  questions        {u['questions']} from {u['users']} people  {u['by_source']}")
    print(f"  failed           {u['failed']} ({(u['failure_rate'] or 0) * 100:.1f}%)  {u['errors']}")
    print(f"  answer time      median {lat['median']}s, p90 {lat['p90']}s, first words {lat['first_words_median']}s;"
          f" {(u['under_30s'] or 0) * 100:.0f}% under 30 s")
    fb = u["feedback"]
    print(f"  feedback         {fb['up']} up / {fb['down']} down"
          + (f", satisfaction {fb['satisfaction'] * 100:.0f}%" if fb["satisfaction"] is not None else ""))
    print(f"  tools            {', '.join(f'{k} {v}' for k, v in list(u['tools'].items())[:8]) or '-'}")
    print("  day         questions  users  failed  median_s  up/down")
    for d in u["daily"]:
        print(f"  {d['day']}  {d['questions']:9}  {d['users']:5}  {d['failed']:6}  {d['median_s'] or '-':>8}"
              f"  {d['up']}/{d['down']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Local usage metrics for The Watcher (no data leaves the host)")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    async def go():
        from app.db import session_scope

        async with session_scope() as s:
            return await usage(s, a.days)

    u = asyncio.run(go())
    if a.json:
        import json

        print(json.dumps(u, indent=2, default=str))
    else:
        _print(u)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
