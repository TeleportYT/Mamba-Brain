# Sanitized reports for vendor support (TAC)

Sometimes a vendor's support (Cisco TAC, VMware by Broadcom, others) needs a report about a problem or about
the environment. The **TAC reports** page makes one that can leave the site: every real name, address and secret
is replaced by a placeholder, a person reviews it, and only then can it be downloaded.

## The flow

1. **New report**, from one of:
   - *Paste text*: any report, answer, log excerpt or command output.
   - *Watcher answer*: one of The Watcher's answers and the question before it (also: "TAC report" under an answer).
   - *Alert*: a live alert, what was verified and how it changed (also: "Make a TAC report" in an alert's details).
   - *Past incident*: the recorded facts of a cleared incident (the same facts as postmortem drafts).
   - *Environment state*: product versions per site and the verified alerts now.

   Tick **Write it up as a TAC case first** to have The Watcher rewrite the facts as problem, impact, environment,
   timeline, errors, what was checked and the ask (on-prem model; a fixed template without one). Masking runs after.
2. **Review**: the original (stays on the server) and the sanitized copy side by side, every change highlighted,
   and the table of what was masked. Mask a word the rules missed (this report or every report), keep a word that
   is not sensitive (this report; admins can keep one for every report), or edit the sanitized text by hand.
3. **Leak check**: runs on every change. It looks for the denylist and secret rules (`app.leakcheck`), any real
   value that was replaced, and anything the detectors still find. With a hit the report can't be approved.
4. **Approve for sending**: an engineer confirms they reviewed it. With `MAMBA_TAC_FOUR_EYES=true` the approver
   must be someone other than the author. Any later edit sends it back to draft.
5. **Download** `.md` or `.txt`. The leak check runs again first (the rules may have grown since approval).
6. **Read TAC's reply**: paste their answer to see it with the real names. Not stored.

Every step is in the audit log. Viewers can look; engineers make, review, approve and download.

## What is masked

| What | Becomes | Notes |
|---|---|---|
| IPv4 | `198.18.x.y` | Each real /24 gets its own /24 in 198.18.0.0/15 (RFC 2544, never routed) and the host part stays, so "same subnet" stays true. `ip_mode: token` gives `IP-1`, `IP-2` instead. |
| IPv6 | `2001:db8:…` | Per /64, interface ID kept. |
| MAC | `02:00:00:00:00:01` | Locally administered. |
| Host names, URLs, `\\server\share` | `host-1.example.net` | Vendor domains (cisco.com, vmware.com, …) are kept. |
| E-mail | `user1@example.net` | |
| ACI names | `TENANT-1`, `AP-1`, `EPG-1`, `BD-1`, `VRF-1`, `L3OUT-1`, `CONTRACT-1`, … | From DNs (`uni/tn-X/ap-Y/epg-Z`) and from text ("EPG web-prod", `"tenant": "X"`). |
| Avi names | `VS-1`, `POOL-1`, `SEGROUP-1`, `CLOUD-1`, … | From object refs (`/api/virtualservice/…#name`) and text. |
| User names, `DOMAIN\user` | `USER-1`, `DOMAIN-1` | |
| Serial numbers | `SERIAL-1` | |
| Site names, controller hosts | `SITE-1`, … | From the Sites page / `.env`. |
| Glossary names, denylist, team list | by kind | Glossary aliases share their name's placeholder. |
| Secrets | `<redacted>` | Same rules as indexing. Never stored anywhere, not even in the mapping. |

The same name always gets the same placeholder in a report, also inside compound names (`phys-ORION` becomes
`phys-TENANT-1`). Kept as they are because TAC needs them and they identify nobody: product names, versions,
fault codes, node IDs, interfaces, models, built-in names (`common`, `infra`, `mgmt`, `default`), loopback,
netmasks and documentation ranges.

## Configuration (no code changes)

- `sanitize.yaml` at the top of the import folder (or `MAMBA_TAC_SANITIZE_FILE`): see
  [sanitize.yaml.example](sanitize.yaml.example). Read on every sanitize; a broken file keeps the built-in rules on
  and says so in **Masking rules**.
- The site glossary (`glossary.yaml` in the import folder): every name that is not `public: true` is masked.
- The private denylist (`MAMBA_DENYLIST_HOST_FILE`): every regex is masked and checked.
- The **Masking rules** dialog on the page: the team's own list (engineers add "always mask"; admins add
  "never mask" and remove entries).
- `MAMBA_TAC_FOUR_EYES=true`: the approver must not be the author.

## What stays on the site

The original report, the mapping (real name -> placeholder) and the leak check's excerpts are shown on this
server only, to signed-in users. Only the approved, sanitized text is ever exported. A placeholder is never
reused for another name in the same report, so one TAC has already seen keeps its meaning.
