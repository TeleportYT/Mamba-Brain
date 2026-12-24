# Sources: what The Watcher reads, and approving what it learns

Admins manage everything here on the **Sources** page (header, folder-tree icon). Nothing in this guide needs an
.env edit, a restart or a new import.

## Upgrading to v0.3.2

On the first start, the share in `.env` (`MAMBA_SMB_SERVER` / `MAMBA_SMB_SHARE` / `MAMBA_SMB_PATHS`) and the
import folder are copied into the page as **Team share** and **Import folder**, with approval on
(`MAMBA_SOURCES_REVIEW_DEFAULT=true`). From then on the page is the source of truth and those `.env` lines are
ignored. What was already learned stays; only new and changed files wait for approval.

The share keeps using the login in OpenBao `secret/mamba/smb` until you set one on the page (it is then stored in
`secret/mamba/sites/knowledge-<id>`, no OpenBao policy change needed).

## Choosing folders (the "it read the wrong folder" fix)

1. Sources → **Edit** on the share (or **Windows share** to add another one: server, share name, login).
2. Under **Folders to read**, choose *Only the folders I tick* and tick folders in the tree. Open a folder to see
   its sub-folders and how many readable files it holds. Untick a sub-folder of a ticked folder to skip it.
3. **Check what it would read** lists the files per folder and per type, without learning anything.
4. **Save**. The next sync (every `MAMBA_SMB_INDEX_MINUTES`, or **Sync now**) reads only those folders, and
   forgets what it had learned from anywhere else on that share.

A folder that fails to list (permissions, DFS hiccup) never makes the brain forget what is under it.

## Forgetting files or folders it already learned

Sources → **Choose what to forget** (or **Details**) on a source shows everything remembered from it as a folder tree
with counts. Tick any number of folders and documents, at any depth (or **Select all**, or search for a name and
**Select all matches**), then **Forget selected**. This also works for material learned before the Sources page
existed, and when the share is unreachable, because the tree is read from what The Watcher remembers.

The passages are removed at once and each ticked entry is added to the source's **Skipped** list, so later syncs
leave it out. The files themselves are never touched. To read something again, remove it from *Skipped* in **Edit**.
Forgetting a folder replaces any single files skipped earlier under it.

Something already approved can also be stopped from **Approved → Stop using**. Knowledge the team taught by hand
(Brain → Learned) is retired there, not here.

## Approving what it learns

With **Approve before learning** on (per source), each sync puts new and changed files in **Waiting for
approval** instead of learning them. Engineers and admins see the queue with a preview (secrets blanked); admins
approve or turn down, one by one or selected together. Approving starts a sync, so approved files are in answers
within minutes. While a changed file waits, its previously approved version stays in use. A file turned down is
not learned until it changes again.

## Confluence

**Saves / exports** (air-gapped, no connection needed): drop them in any source, e.g. a `confluence/` folder in
the import folder (`/opt/mamba-brain/imports`):

| What | How it is read |
|---|---|
| Space export, HTML (`.zip`) | every page, without breadcrumbs, attachments list and footer |
| Space export, XML (`.zip` with `entities.xml`) | the current version of every page and blog post (no history, drafts or trash) |
| Exported page `.html` / `.htm` | that page |
| "Export to Word" `.doc`, `.mht`, `.mhtml` | that page (an old binary Word .doc is skipped: save as .docx) |

Each page keeps its title and space with every passage. Biggest export read: `MAMBA_CONFLUENCE_EXPORT_MAX_MB`
(400). A zip that is not a Confluence export is skipped quietly.

**Live (Confluence Server / Data Center):** Sources → **Confluence**: the address (with `/confluence` if it has a
context path), TLS (internal CA, pin the server certificate, or off), and a personal access token of a read-only
user (or username + password). Save, then tick the spaces. Only GET requests are ever sent. Each page is one
document whose citation opens the page in Confluence; a page is read again only when its version changes.
Forgetting a page skips it by page id.

## Import from Claude Code

Sources > **Import from Claude Code** brings in what an earlier Claude Code session learned about the environment:

* **Skills**: choose the skills folder (each skill is a folder with a `SKILL.md`, `name:` and `description:` in its front
  matter, plus any text files next to it). Each becomes a Watcher skill once approved. Skills are guidance only: scripts
  in them are shown, never run, and the preview warns about write steps (`curl -X POST`, `conf t`, `kubectl apply`,
  `rm -rf` ...). An approved skill with the same name as a built-in skill folder is ignored; importing a new version of
  an imported skill replaces the old one when approved. Approved skills are stored in the database, so they survive
  upgrades, and *Stop using* removes one.
* **Memory**: choose the memory folder. `MEMORY.md` is read first, then the files it links, then any other `.md`.
  Index lines (links to other memory files) are dropped; every bullet (with its sub-bullets) or paragraph becomes one
  fact, prefixed with its headings so it reads on its own. Facts already known or waiting are marked and left out.
  Pick how sure they are (verified / observed / hypothesis) and, optionally, which sites or systems they apply to.
  Approved facts become learned knowledge (`source:claude-code`) and show on Brain > Learned, where they can be retired.

Files are read in the browser (text only, hidden folders skipped, up to 600 files / 8 MB) and only sent to this
server. Passwords, keys and tokens are blanked before anything is stored, and facts that still look sensitive are
flagged. Engineers can import; only admins approve. Every step is in the audit log (`claude_import.*`).

## Off-site testing

* `python -m app.sim serve` adds a Confluence simulator on :8448 (token `sim-confluence-pat`).
* `ci/samba-share.sh` starts a real Samba share for `tests/test_knowledge_sources.py -k samba` (also in CI).
