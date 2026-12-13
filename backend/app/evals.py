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

A set may hold `"env"` (defaults applied before the run, your shell wins: the L3 set turns on the
integration templates' simulator) and each question an `area` (results are summed per area) and
`tools_any` (in agent mode, at least one tool called must start with one of these prefixes, so an answer
that guessed instead of asking the right system fails).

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


def apply_env(env: dict) -> None:
    """Set the set's defaults (never over the shell's) and drop cached settings so they take effect."""
    import os

    from app.config import get_settings
    from app.integrations import rest_specs

    changed = False
    for k, v in env.items():
        if k not in os.environ:
            os.environ[k] = str(v)
            changed = True
    if changed:
        get_settings.cache_clear()
        rest_specs.cache_clear()


async def warm_demo() -> list[str]:
    """Give a fresh demo/simulator database what the worker gives the running stack at startup.

    Without it, a run on an empty database (a new sqlite file, a CI job) has no indexed team docs, no
    alerts on the Critical panel, no incident history and no knowledge gaps, so questions about runbooks,
    "seen this before" or "what is on fire" fail for a reason that has nothing to do with the answer.
    Only in demo mode or with MAMBA_SEED_DEMO_HISTORY: never against a real fabric. Safe to repeat.
    """
    from app.config import get_settings
    from app.engine import gaps, history
    from app.jobs import run_job

    s = get_settings()
    if not (s.demo_mode or s.seed_demo_history):
        return []
    async with session_scope() as ses:
        await history.seed_demo(ses)
        await gaps.seed_demo(ses)
    done = ["history", "gaps"]
    for job in ("aci_critical", "avi_critical", "grafana_critical", "smb_index", "nightly_audit"):
        await run_job(job, force=True, trigger="eval")
        done.append(job)
    return done


async def one(item: dict) -> dict:
    from app.config import get_settings

    if get_settings().demo_mode:
        # the simulator's faults and changes sit at fixed times before it started; a set takes an hour or
        # more on a slow endpoint, so "what changed in the last hour" would find nothing by the end
        from app.connectors import fixtures

        fixtures.reanchor()
    t0 = time.perf_counter()
    async with session_scope() as s:
        r = Reasoner(s)
        try:
            events = [ev async for ev in r.run(item["q"])]
        finally:
            await close_clients(r)
    answer = "".join(e["text"] for e in events if e["type"] == "token")
    tools = [e["detail"] for e in events if e["type"] == "trace" and e["step"] == "observe"]
    called = [e["tool"] for e in events if e["type"] == "trace" and e.get("tool")]
    live = sum(e.kind == "live" for e in r.evidence)
    low = answer.lower()
    missing = [g for g in item.get("facts", []) if not any(a.lower() in low for a in g)]
    wrong = [w for w in item.get("wrong", []) if re.search(w, answer, re.I)]
    errors = [e["message"] for e in events if e["type"] == "error"]
    want = item.get("tools_any") or []
    # guided mode picks tools by keyword, not the model: only hold the model to the right system
    wrong_system = bool(want) and r.mode == "agent" and not any(c.startswith(tuple(want)) for c in called)
    if wrong_system:
        wrong.append("asked none of: " + ", ".join(want))
    ok = not missing and not wrong and not errors and (live > 0 or item.get("live") is False)
    # an endpoint failure (timeout, overload, auth) says nothing about the answer: count it apart
    status = "PASS" if ok else "ENDPOINT" if errors else "FAIL"
    return {"q": item["q"], "area": item.get("area", ""), "called": called, "pass": ok,
            "status": status, "retries": r.timing.get("retries", 0), "mode": r.mode,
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
    ap.add_argument("--no-warm", action="store_true",
                    help="don't index sample docs / seed demo history, alerts and gaps first (demo mode only)")
    a = ap.parse_args(argv)
    path = Path(a.set) if a.set.endswith(".json") else SETS / f"{a.set}.json"
    data = json.loads(path.read_text())
    items = data["questions"]
    apply_env(data.get("env") or {})
    await init_db()
    if not a.no_warm and (warmed := await warm_demo()):
        print("warmed demo data: " + ", ".join(warmed))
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
                print("        " + (w.upper() if w.startswith("asked none") else "WRONG FACT: matches " + w))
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
    areas = sorted({r["area"] for r in answered if r["area"]})
    if len(areas) > 1:
        print("by area: " + ", ".join(f"{ar} {sum(r['pass'] for r in answered if r['area'] == ar)}/"
                                      f"{sum(r['area'] == ar for r in answered)}" for ar in areas))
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
