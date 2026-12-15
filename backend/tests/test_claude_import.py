"""Import from Claude Code: skills and MEMORY.md facts, previewed with secrets blanked, staged for approval."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app import claude_import as ci
from app import skills

SKILL = """---
name: bgp-flap-triage
description: How Mamba triages a flapping BGP peer on a border leaf. Use for BGP down or flap questions.
---
1. Check the L3Out peer state on node-201 and node-202.
2. If the peer is down, look at the firewall side.
3. To reset: curl -X POST https://apic/api/mo/... (needs a person)
"""

MEMORY = """# Memory index
- [Fabric facts](fabric.md): ACI fabrics and their quirks
- [Team preferences](prefs.md)
"""

FABRIC = """---
name: fabric facts
description: ACI fabrics
---
## DC1
- DC1 has two border leaves, node-201 and node-202, that carry every L3Out.
- The APIC service account is mamba-ro, password: hunter2-very-secret
  - it is security-domain restricted, so selfcheck shows a WARN

## DC2
DC2 runs APIC 6.0 and is the only fabric with Multi-Pod.

- short
"""

PREFS = """- The team never wants answers that use the word shift; Mamba is the L3 team.
- Root cause of the March outage turned out to be an MTU mismatch on the IPN links.
"""


def _upload():
    return [
        {"path": "claude/skills/bgp-flap-triage/SKILL.md", "content": SKILL},
        {"path": "claude/skills/bgp-flap-triage/reference.md", "content": "Peer AS 65020 on fw-edge-a/b."},
        {"path": "claude/skills/bgp-flap-triage/collect.sh",
         "content": "#!/bin/sh\nexport TOKEN='abcdefghijkl'\n"},  # leakcheck: allow
        {"path": "claude/skills/broken/SKILL.md", "content": "---\nname: broken\n---\nno description"},
        {"path": "claude/skills/bgp-flap-triage/diagram.png", "content": "\x89PNG"},
        {"path": "claude/memory/MEMORY.md", "content": MEMORY},
        {"path": "claude/memory/fabric.md", "content": FABRIC},
        {"path": "claude/memory/prefs.md", "content": PREFS},
        {"path": "claude/.git/config", "content": "x"},
    ]


def test_split_facts():
    facts = ci.split_facts(FABRIC)
    texts = [t for _, t in facts]
    assert texts[0].startswith("DC1 has two border leaves")
    assert "security-domain restricted" in texts[1]  # a sub-bullet stays with its parent
    assert facts[0][0] == "fabric facts > DC1" and facts[2][0] == "fabric facts > DC2"
    assert ci.split_facts(MEMORY) == []  # the index's link lines are not facts


async def test_preview_blanks_secrets_and_flags_writes():
    from app.db import session_scope

    async with session_scope() as s:
        p = await ci.preview(s, _upload())
    sk = {x["name"]: x for x in p["skills"]}
    good = sk["bgp-flap-triage"]
    assert good["error"] == "" and set(good["files"]) == {"reference.md", "collect.sh"}
    assert any("HTTP write" in w for w in good["warnings"])
    assert good["secrets_blanked"] >= 1
    assert "description" in sk["broken"]["error"]
    assert any("diagram.png" in x for x in p["skipped"])
    facts = p["facts"]
    texts = [f["text"] for f in facts]
    assert not any("hunter2" in t for t in texts) and any("<redacted>" in t for t in texts)
    assert all(len(t) >= 20 for t in texts) and not any(t.endswith("short") for t in texts)
    kinds = {f["text"].split(":")[0] if ":" in f["text"][:30] else f["text"][:20]: f["kind"] for f in facts}
    assert "preference" in kinds.values() and "lesson" in kinds.values()
    assert [f["file"].rsplit("/", 1)[-1] for f in facts][:1] == ["fabric.md"]  # MEMORY.md's order


def _login(c, user):
    r = c.post("/api/auth/login", json={"username": user, "password": "mamba"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_import_stage_and_approve():
    from app.main import app

    with TestClient(app) as c:
        admin, viewer = _login(c, "admin"), _login(c, "viewer1")
        assert c.post("/api/claude-import/preview", json={"files": _upload()}, headers=viewer).status_code == 403
        p = c.post("/api/claude-import/preview", json={"files": _upload()}, headers=admin).json()
        idx = [f["idx"] for f in p["facts"]]
        r = c.post("/api/claude-import/stage", headers=admin,
                   json={"files": _upload(), "skills": ["bgp-flap-triage", "broken"], "facts": idx,
                         "applies_to": ["DC1"]}).json()
        assert r["skills"] == ["bgp-flap-triage"] and r["facts"] == len(idx)
        assert any("broken" in x for x in r["skipped"])
        again = c.post("/api/claude-import/stage", headers=admin,
                       json={"files": _upload(), "skills": ["bgp-flap-triage"], "facts": idx}).json()
        assert again["skills"] == [] and again["facts"] == 0  # same skill version and facts already waiting

        assert skills.get("bgp-flap-triage") is None  # not used before approval
        pending = c.get("/api/claude-import/skills", headers=admin).json()["skills"]
        sid = next(x["id"] for x in pending if x["name"] == "bgp-flap-triage")
        assert c.post("/api/claude-import/skills/decide", json={"ids": [sid], "decision": "approve"},
                      headers=viewer).status_code == 403
        c.post("/api/claude-import/skills/decide", json={"ids": [sid], "decision": "approve"}, headers=admin)
        sk, text = skills.read("bgp-flap-triage")
        assert "node-201" in text and "reference.md" in text and "collect.sh" in text
        assert "65020" in skills.read("bgp-flap-triage", "reference.md")[1]
        try:
            skills.read("bgp-flap-triage", "collect.sh")
            raise AssertionError("a script must not be readable as instructions")
        except PermissionError:
            pass
        assert "bgp-flap-triage" in skills.prompt_block()

        facts = c.get("/api/claude-import/facts", headers=admin).json()["facts"]
        assert len(facts) == len(idx)
        assert all("source:claude-code" in f["tags"] and "applies:DC1" in f["tags"] for f in facts)
        r = c.post("/api/claude-import/facts/decide", headers=admin,
                   json={"ids": [facts[0]["id"]], "decision": "approve"}).json()
        assert r["decided"] == 1
        c.post("/api/claude-import/facts/decide", headers=admin,
               json={"ids": [f["id"] for f in facts[1:]], "decision": "reject"})
        learned = c.get("/api/knowledge/learned", headers=admin).json()
        assert "DC1 has two border leaves" in str(learned)
        log = {x["action"] for x in c.get("/api/audit-log", headers=admin).json()}
        assert {"claude_import.staged", "claude_import.skill.approved", "memory.approve"} <= log

        # turn the skill off again: not used any more
        c.post("/api/claude-import/skills/decide", json={"ids": [sid], "decision": "reject"}, headers=admin)
        assert skills.get("bgp-flap-triage") is None


def test_refresh_snapshot_survives_restart():
    asyncio.run(ci.refresh_skills())  # no approved rows left: nothing imported
    assert all(s.texts is None for s in skills.load()[0])


def test_prose_passwords_are_blanked():
    from app.ingestion.redact import redact

    assert "hunter2pass" not in redact("Health monitor password is hunter2pass for the lab", data=True)
    assert redact("The password is stored in OpenBao", data=True) == "The password is stored in OpenBao"
    assert redact("the token was abcd1234.", data=True) == "the token was <redacted>"
