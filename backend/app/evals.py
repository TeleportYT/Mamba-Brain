"""Answer-quality evals against the simulator, with a dev set and a held-out set.

    python -m app.evals                 # dev set
    python -m app.evals --set heldout   # before a release: questions never used for tuning
    python -m app.evals --json out.json

Run it where the stack runs in demo mode or against the simulator (Mac rehearsal, CI with a
real model key). It prints the answers, so never run it against the real on-prem fabric:
on-prem, use `python -m app.contract`, which reports counts and timings only.

A question passes when every `facts` group has at least one alternative in the answer and,
unless `"live": false`, the answer was built on at least one live read.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from app.db import init_db, session_scope
from app.engine.reasoning import Reasoner, close_clients

SETS = Path(__file__).resolve().parent.parent / "evals"


async def one(item: dict) -> dict:
    t0 = time.perf_counter()
    async with session_scope() as s:
        r = Reasoner(s)
        try:
            events = [ev async for ev in r.run(item["q"])]
        finally:
            await close_clients(r)
    answer = "".join(e["text"] for e in events if e["type"] == "token")
    tools = [e["detail"] for e in events if e["type"] == "trace" and e["step"] == "observe"]
    live = sum(e.kind == "live" for e in r.evidence)
    low = answer.lower()
    missing = [g for g in item.get("facts", []) if not any(a.lower() in low for a in g)]
    errors = [e["message"] for e in events if e["type"] == "error"]
    ok = not missing and not errors and (live > 0 or item.get("live") is False)
    return {"q": item["q"], "pass": ok, "mode": r.mode, "seconds": round(time.perf_counter() - t0, 1),
            "tools": tools, "live_facts": live, "missing": missing, "errors": errors, "answer": answer}


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", default="dev", help="dev | heldout | path to a JSON file")
    ap.add_argument("--json", help="write results here")
    ap.add_argument("--min-pass", type=float, default=0.8, help="exit 1 below this pass rate")
    ap.add_argument("--quiet", action="store_true", help="don't print answers")
    a = ap.parse_args(argv)
    path = Path(a.set) if a.set.endswith(".json") else SETS / f"{a.set}.json"
    items = json.loads(path.read_text())["questions"]
    await init_db()
    results = []
    for item in items:
        res = await one(item)
        results.append(res)
        mark = "PASS" if res["pass"] else "FAIL"
        print(f"{mark}  {res['seconds']:5.1f}s  [{res['mode']}] {res['q']}")
        if res["tools"]:
            print("        tools: " + "; ".join(res["tools"]))
        if res["missing"]:
            print("        missing: " + " AND ".join("/".join(g) for g in res["missing"]))
        for err in res["errors"]:
            print("        error: " + err)
        if not a.quiet:
            print("        " + res["answer"].strip().replace("\n", "\n        ")[:1500])
    rate = sum(r["pass"] for r in results) / max(1, len(results))
    print(f"\n{sum(r['pass'] for r in results)}/{len(results)} passed ({rate:.0%}) on {path.name}")
    if a.json:
        Path(a.json).write_text(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if rate >= a.min_pass else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
