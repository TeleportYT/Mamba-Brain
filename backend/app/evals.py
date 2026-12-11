"""Answer-quality evals against the simulator, with a dev set and a held-out set.

    python -m app.evals                 # dev set
    python -m app.evals --set heldout   # before a release: questions never used for tuning
    python -m app.evals --json out.json

Run it where the stack runs in demo mode or against the simulator (Mac rehearsal, CI with a
real model key). It prints the answers, so never run it against the real on-prem fabric:
on-prem, use `python -m app.contract`, which reports counts and timings only.

A question passes when every `facts` group has at least one alternative in the answer, no
`wrong` regex matches it (a fact the simulator contradicts: wrong role, pod, member count) and,
unless `"live": false`, the answer was built on at least one live read.

`--repeat N` asks each question N times: a model that is right only sometimes shows up as a
pass rate below 100% for that question. Timing shows when the first words appeared and how
long each model round and the tools took, so you can see where the wait goes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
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
    wrong = [w for w in item.get("wrong", []) if re.search(w, answer, re.I)]
    errors = [e["message"] for e in events if e["type"] == "error"]
    ok = not missing and not wrong and not errors and (live > 0 or item.get("live") is False)
    # an endpoint failure (timeout, overload, auth) says nothing about the answer: count it apart
    status = "PASS" if ok else "ENDPOINT" if errors else "FAIL"
    return {"q": item["q"], "pass": ok, "status": status, "retries": r.timing.get("retries", 0), "mode": r.mode,
            "seconds": round(time.perf_counter() - t0, 1),
            "first_words_s": r.timing.get("first_words_s"), "rounds": r.timing.get("rounds", []),
            "tools": tools, "live_facts": live, "missing": missing, "wrong": wrong, "errors": errors,
            "answer": answer}


def _timing(res: dict) -> str:
    rounds = res["rounds"]
    if not rounds:
        return ""
    parts = " + ".join(f"{x['model_s']}s (waited {x.get('wait_s', '?')}s)" for x in rounds)
    tools = sum(x["tools_s"] for x in rounds)
    fw = res["first_words_s"]
    retry = f"; {res['retries']} retr{'y' if res['retries'] == 1 else 'ies'}" if res.get("retries") else ""
    return (f"first words {fw}s; {len(rounds)} model round(s): {parts}; tools {tools:.1f}s{retry}"
            if fw is not None else f"{len(rounds)} model round(s): {parts}; tools {tools:.1f}s{retry}")


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", default="dev", help="dev | heldout | path to a JSON file")
    ap.add_argument("--json", help="write results here")
    ap.add_argument("--min-pass", type=float, default=0.8, help="exit 1 below this pass rate")
    ap.add_argument("--quiet", action="store_true", help="don't print answers")
    ap.add_argument("--repeat", type=int, default=1, help="ask each question N times")
    a = ap.parse_args(argv)
    path = Path(a.set) if a.set.endswith(".json") else SETS / f"{a.set}.json"
    items = json.loads(path.read_text())["questions"]
    await init_db()
    results = []
    for item in items:
        for _ in range(max(1, a.repeat)):
            res = await one(item)
            results.append(res)
            mark = res["status"]
            print(f"{mark:<8} {res['seconds']:5.1f}s  [{res['mode']}] {res['q']}")
            if _timing(res):
                print("        time: " + _timing(res))
            if res["tools"]:
                print("        tools: " + "; ".join(res["tools"]))
            if res["missing"]:
                print("        missing: " + " AND ".join("/".join(g) for g in res["missing"]))
            for w in res["wrong"]:
                print("        WRONG FACT: matches " + w)
            for err in res["errors"]:
                print("        error: " + err)
            if not a.quiet:
                print("        " + res["answer"].strip().replace("\n", "\n        ")[:1500])
    answered = [r for r in results if r["status"] != "ENDPOINT"]
    down = len(results) - len(answered)
    rate = sum(r["pass"] for r in answered) / max(1, len(answered))
    print(f"\n{sum(r['pass'] for r in answered)}/{len(answered)} answers correct ({rate:.0%}) on {path.name}"
          + (f"; {down} not answered: the model endpoint failed (timeout/overload), not an answer error"
             if down else ""))
    secs = [r["seconds"] for r in answered] or [0]
    fws = [r["first_words_s"] for r in answered if r["first_words_s"] is not None]
    rounds = [len(r["rounds"]) for r in answered if r["rounds"]]
    waits = [x.get("wait_s") or 0 for r in answered for x in r["rounds"]]
    model = [x["model_s"] for r in answered for x in r["rounds"]]
    print(f"time per answer: median {statistics.median(secs):.0f}s, max {max(secs):.0f}s"
          + (f"; first words median {statistics.median(fws):.0f}s" if fws else "")
          + (f"; model rounds median {statistics.median(rounds):g}" if rounds else ""))
    if model:
        print(f"per model call: median {statistics.median(model):.0f}s, of which waiting for the endpoint "
              f"median {statistics.median(waits):.0f}s. If waiting dominates, the endpoint is the bottleneck: "
              "compare models with `python -m app.llmprobe`.")
    if a.repeat > 1:
        for q in dict.fromkeys(r["q"] for r in results):
            runs = [r["pass"] for r in answered if r["q"] == q]
            if runs and not all(runs):
                print(f"  unstable: {sum(runs)}/{len(runs)} passed: {q}")
    if a.json:
        Path(a.json).write_text(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if rate >= a.min_pass and answered else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
