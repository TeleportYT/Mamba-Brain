#!/usr/bin/env python3
"""Claude Code Stop hook: distil durable network insights from a session and
stage them in Mamba Brain as PENDING memory proposals (an admin approves).

* Stdlib only, never blocks Claude Code: always exits 0, short timeouts.
* Filters noise: code blocks, tool output, chit-chat, anything that looks like
  a secret (passwords, tokens, keys, community strings) is dropped, not sent.
* Dedupes locally so the same insight is not proposed twice.

Install:
  cp session_distiller_hook.py ~/.claude/hooks/
  merge claude-settings-hook.json into ~/.claude/settings.json
  export MAMBA_URL=https://mamba.dc.local  MAMBA_MCP_TOKEN=<token from the UI>
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sys
import urllib.request
from pathlib import Path

MAMBA_URL = os.environ.get("MAMBA_URL", "https://mamba.dc.local").rstrip("/")
TOKEN = os.environ.get("MAMBA_MCP_TOKEN", "")
STATE = Path.home() / ".mamba" / "distilled.json"
MAX_PROPOSALS = 5

DOMAIN = re.compile(
    r"\b(EPG|BD|VRF|L3Out|contract|filter|tenant|APIC|ACI|leaf|spine|vPC|VLAN|VXLAN|BGP|OSPF|"
    r"Avi|NSX ALB|virtual ?service|VS|pool|SE group|health monitor|cert|SSL|TLS|Grafana|alert|"
    r"runbook|rollback|MTU|LACP|PBR|subnet)\b|vs-[\w-]+|pool-[\w-]+|"
    r"(חוזה|ניתוב|תעודה|מאזן עומסים|רולבק|חזרה)", re.I)
INSIGHT = re.compile(
    r"\b(turns out|root cause|the (real )?(issue|problem|fix) (was|is)|gotcha|caveat|lesson|we learned|"
    r"important(ly)?:|note that|must (always|never)|never .* without|always .* before|"
    r"doesn't|does not|isn't|is not (actually|really))\b|"
    r"(מסתבר|שורש הבעיה|חשוב לזכור|אסור|תמיד לבדוק|הלקח)", re.I)
SECRET = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|bearer\s+\S+|private key|BEGIN [A-Z ]*KEY|"
    r"community\s+\S+|enable secret|snmp-server community|AKIA[0-9A-Z]{12,}|eyJ[\w-]{10,}\.)", re.I)
CODE_FENCE = re.compile(r"```.*?```", re.S)


def _texts(entry: dict) -> list[tuple[str, str]]:
    """(role, text) pairs from one transcript line; skips tool calls/results."""
    msg = entry.get("message") or {}
    role = msg.get("role") or entry.get("type", "")
    content = msg.get("content")
    if isinstance(content, str):
        return [(role, content)]
    out = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            out.append((role, block.get("text", "")))
    return out


def candidates(transcript: Path) -> list[str]:
    found: list[str] = []
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("isSidechain") or entry.get("type") not in ("user", "assistant"):
            continue
        for role, text in _texts(entry):
            text = CODE_FENCE.sub(" ", text)
            for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
                s = sent.strip(" -*#>\t")
                if not (40 <= len(s) <= 400):
                    continue
                if SECRET.search(s):
                    continue
                if DOMAIN.search(s) and INSIGHT.search(s):
                    found.append(s)
    # keep order, drop near-duplicates
    seen, uniq = set(), []
    for s in found:
        k = re.sub(r"\W+", " ", s.lower()).strip()
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    return uniq[:MAX_PROPOSALS]


def _load_state() -> set[str]:
    try:
        return set(json.loads(STATE.read_text()))
    except Exception:
        return set()


def _save_state(hashes: set[str]) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(sorted(hashes)[-2000:]))


def stage(content: str, session_id: str) -> bool:
    req = urllib.request.Request(
        f"{MAMBA_URL}/api/memory/proposals",
        data=json.dumps({"content": content, "tags": ["claude-code"], "session_id": session_id,
                         "source_client": socket.gethostname()}).encode(),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        method="POST",  # to Mamba's own staging API only; never to network devices
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return 200 <= r.status < 300


def main() -> int:
    try:
        hook = json.load(sys.stdin)
    except Exception:
        return 0
    if hook.get("stop_hook_active") or not TOKEN:
        return 0
    tp = Path(hook.get("transcript_path", "")).expanduser()
    if not tp.is_file():
        return 0
    done = _load_state()
    for c in candidates(tp):
        h = hashlib.sha256(c.encode()).hexdigest()[:16]
        if h in done:
            continue
        try:
            if stage(c, hook.get("session_id", "")):
                done.add(h)
        except Exception:
            break  # Mamba unreachable: try again next session
    _save_state(done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
