# Skills

A skill is a folder with a `SKILL.md`: the same format as Claude skills. Put skills here, one folder each. The
Watcher sees each skill's name and description, and reads the full instructions with its `use_skill` tool when
a question fits. So many skills cost little context.

```
skills/
  bgp-flap-triage/
    SKILL.md        # required
    timers.md       # optional reference files (.md .txt .yaml .yml .json .csv) The Watcher can read
```

```markdown
---
name: bgp-flap-triage
description: How Mamba triages a flapping BGP peer on a border leaf. Use for BGP down or flapping questions.
---
1. Check the L3Out peer state and when it last changed.
2. Check recent APIC changes on the border leaves.
3. Compare the timers with timers.md.
4. If the peer is still flapping, a human clears the session after the checks above.
```

**Read-only.** The Watcher follows a skill with its own read-only tools. It never runs a file a skill ships
(scripts are listed as "not run"), and a skill can't widen what The Watcher may do: steps that would change a
system go under "For a human:", like runbook steps.

Skills are also loaded from the knowledge pack's `skills/` folder (`MAMBA_SKILLS_DIRS`, default
`/app/skills.d,/knowledge-pack/skills`). If two folders hold the same skill name, this folder wins.
Keep `SKILL.md` under about 5,000 characters and move detail into reference files.

`GET /api/skills` lists what loaded and why any skill was skipped. Reload with `POST /api/integrations/reload`
(admin) or restart. Folders here stay in place on upgrade: the bundle ships only this README.
