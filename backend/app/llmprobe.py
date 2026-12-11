"""How fast is the model endpoint itself? Raw timings, no Watcher logic in between.

    python -m app.llmprobe                                  # the configured model, 3 runs
    python -m app.llmprobe --list                           # models the endpoint serves
    python -m app.llmprobe --model z-ai/glm-5.3-flash --model qwen/<name> --runs 3

For each model it sends a tiny prompt (a few words out) twice: plain, and with The Watcher's
tool definitions attached (that is what every chat turn carries). It reports, per call:
  wait   time until the endpoint sent anything (queue + prompt processing)
  think  time spent in hidden reasoning before visible words or a tool call
  total  whole call
If `wait` dominates, the endpoint is busy (shared/free tier) and nothing in The Watcher will fix
it; on a dedicated on-prem endpoint it should be a second or two. Sends no infrastructure data.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from dataclasses import replace

from app.config import ChatMessage, ToolsUnsupported, get_llm
from app.engine.reasoning import TOOLS


async def one_call(llm, with_tools: bool) -> dict:
    msgs = [ChatMessage("system", "You are a network assistant."),
            ChatMessage("user", "Reply with exactly: OK" if not with_tools else "Are any Avi virtual services down?")]
    t0 = time.perf_counter()
    first = think_end = None
    kinds: list[str] = []
    stream = llm.stream_chat(msgs, TOOLS, max_tokens=300) if with_tools else llm.stream_events(msgs, max_tokens=64)
    try:
        async for kind, _ in stream:
            now = time.perf_counter()
            if kind == "retry":
                kinds.append("retry")
                continue
            if first is None:
                first = now
            if kind in ("content", "tool_calls") and think_end is None:
                think_end = now
            kinds.append(kind)
    except ToolsUnsupported:
        return {"error": "tools rejected"}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    end = time.perf_counter()
    first = first or end
    return {"wait": first - t0, "think": (think_end or end) - first, "total": end - t0,
            "tool_call": "tool_calls" in kinds, "retries": kinds.count("retry")}


def _fmt(rows: list[dict], key: str) -> str:
    vals = [r[key] for r in rows if key in r]
    return f"{statistics.median(vals):5.1f}s" if vals else "    -"


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", action="append", help="model name (repeat to compare); default: configured")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--list", action="store_true", help="list the models the endpoint serves")
    a = ap.parse_args(argv)
    base = get_llm()
    if base.provider == "stub":
        print("MAMBA_LLM_PROVIDER=stub: nothing to probe")
        return 1
    if a.list:
        for m in sorted((await base.health())["models"]):
            print(m)
        return 0
    print(f"endpoint {base.base_url}  reasoning_effort={base.reasoning_effort or '-'}  runs={a.runs}")
    print(f"{'model':<44} {'call':<11} {'wait':>6} {'think':>6} {'total':>6}  notes")
    for model in a.model or [base.model]:
        llm = replace(base, model=model, _http=None)
        for with_tools in (False, True):
            rows = [await one_call(llm, with_tools) for _ in range(a.runs)]
            ok = [r for r in rows if "error" not in r]
            notes = [r["error"] for r in rows if "error" in r]
            if with_tools and ok:
                notes.append(f"called a tool {sum(r['tool_call'] for r in ok)}/{len(ok)}")
            if sum(r.get("retries", 0) for r in ok):
                notes.append(f"{sum(r['retries'] for r in ok)} retries")
            print(f"{model[:44]:<44} {'with tools' if with_tools else 'plain':<11} {_fmt(ok, 'wait')} "
                  f"{_fmt(ok, 'think')} {_fmt(ok, 'total')}  {'; '.join(dict.fromkeys(notes))}")
        if llm._http is not None:
            await llm._http.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
