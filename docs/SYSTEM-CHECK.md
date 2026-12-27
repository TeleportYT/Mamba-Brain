# Checking the whole system

Use this after every install or upgrade, or whenever something feels wrong. Four parts: one command, a prompt for an
AI assistant on the Mamba host, a prompt for The Watcher, and five minutes of clicking.

## 1. The command

In the install folder (`/opt/mamba-brain`, or `C:\mamba-brain` on Windows; the command is the same in PowerShell):

```
docker compose exec backend python -m app.syscheck --ldap-user 'CORP\you'
```

It asks for your AD password once (used for one sign-in and one directory search, never stored). Leave out
`--ldap-user ...` to skip that part. With real systems it takes a few minutes. It changes nothing.

It covers the Health page, the self-check (every login is read-only), the contract test (every read Mamba needs),
the scheduled jobs, permissions and the directory finder, the Networks page, and whether forgotten folders stayed
forgotten. The last line is the verdict: `RESULT: PASS`, `WARN` or `FAIL`.

**This report may leave the closed network.** It holds only pass/fail, counts, timings, HTTP status codes and error
class names; sites and sources are numbered, never named. Nothing else does: `python -m app.selfcheck`, the logs, the
pages and The Watcher's answers name real systems, so they stay on-site.

## 2. Prompt for an AI assistant on the Mamba host

For an assistant that can run commands on the host (such as Claude Code). First run the command above yourself with
`--ldap-user`, because the assistant must not have your password.

**Only use an assistant whose model runs inside the closed network** (your on-prem AI API): in step 3 it reads logs
that name real systems. With any other model, delete step 3 from the prompt; what is left shows it no names.

Then paste this:

```text
Check that Mamba Brain works on this host after an upgrade, and tell me what to fix.

Rules
- Look only. Do not change .env, files, containers, volumes, OpenBao or the database, and do not restart anything.
  If a fix is needed, show me the exact command and wait.
- Never ask for, print or read a password, token or key. Do not open .env, tls/ or backups/. To read one setting,
  search .env for that one MAMBA_ line, and never for a line with PASSWORD, SECRET, TOKEN or KEY in its name.
- Nothing about our environment may leave this network. In your report write only pass/fail, counts, timings, HTTP
  status codes and the site-1 / source-1 numbers from the check. No host, site, tenant, user, group or folder names,
  no addresses, no log lines.
- Report what the commands print. If a command did not run, say so; do not guess its result.

Steps (in the install folder: /opt/mamba-brain, or C:\mamba-brain on Windows)
1. docker compose ps -a
   Every service should be running. openbao-init is a one-time job: "exited (0)" is right for it.
2. docker compose exec -T backend python -m app.syscheck
   This takes a few minutes. Give it up to 15 minutes before you call it stuck.
3. For each FAIL, find the cause on this host: docker compose exec -T backend python -m app.selfcheck, and
   docker compose logs --tail 200 <service>. Compare with "Known on-prem situations" and "Upgrades and recovery" in
   docs/ONPREM-INSTALL.md. Use the names you see there to find the cause, but keep them out of the report.
4. Run step 2 again only if something was "has not run yet": wait 10 minutes first.

These are expected, so list them as "expected" and not as problems:
- self-check "apic" WARN when the APIC user is limited to a security domain (an APIC admin confirms its roles).
- nightly_audit or environment_digest "has not run yet", and Backups WARN "none yet", on the first day.
- SKIP for a system we don't use, and "AD sign-in" SKIP (I test that one myself).
- networks showing many items "to check" and 0 confirmed: nobody has reviewed the map yet.

Report, in this order and under 40 lines
1. Verdict: WORKING, WORKING WITH PROBLEMS or NOT WORKING, with the version and the RESULT line.
2. One table: part (health, self-check, contract, jobs, access, networks, knowledge), pass, warn, fail.
3. Problems, worst first: the check, what it means for the team, the likely cause, the exact fix.
4. Expected warnings, one line each.
5. The three slowest checks with their times.
```

## 3. Prompt for The Watcher

This tests the brain itself: live reads, the learned documents and the network map together. Paste it in the chat.
The answer names real systems, so read it on-site and don't send it out.

```text
Test yourself on our real environment. Use your tools for every point, and say which source each fact came from:
1. Which ACI sites can you read right now, and what is the health of each?
2. How many Avi virtual services are there, and how many are down?
3. What are the open critical alerts, newest first? At most five.
4. Which sites and networks are on our network map, and how many has the team confirmed?
5. Find one of our own documents about a change or upgrade procedure, and quote one line from it.
If you can't read something, say so plainly instead of guessing. Finish with one line: what you could read and what
you could not.
```

It passes when every point has a source, the numbers match APIC and Avi, and it says so where it couldn't read.

## 4. Five minutes of clicking

| Where | Do | Good when |
|---|---|---|
| User menu, top right | Open it | It shows the release you just installed |
| Health | Open it | No red rows; amber ones are explained |
| Sites (admin) | **Test** on each site | Connect, TLS, sign in and read all pass |
| Access (admin) | Search a colleague by part of their name; try a Hebrew name too | They appear with their place in AD |
| Access (admin) | Give one person **Viewer**; they sign in, then you remove it | They can look and ask, but not change anything |
| Networks | Open the **To check** tab; confirm one item you know is right | It moves to confirmed and stays so after **Look again** |
| Sources (admin) | **Choose what to forget** on a source; forget one small folder you don't need | Its count drops to 0, and part 1 reports 0 "still remembered after forgetting" |
| Mission Control | **Investigate** on one alert | The Watcher answers in the chat with live evidence |

Forgetting removes what The Watcher learned, never the files. To bring a folder back, remove it from *Skipped* in the
source's **Edit**; it is read again on the next sync.
