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

Sources → **Details** on a source → find the document (search box) or folder → **Forget**. Its passages are
removed at once and it is added to the source's **Skipped** list, so later syncs leave it out. The file itself is
never touched. To read it again, remove it from *Skipped* in **Edit**.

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

## Off-site testing

* `python -m app.sim serve` adds a Confluence simulator on :8448 (token `sim-confluence-pat`).
* `ci/samba-share.sh` starts a real Samba share for `tests/test_knowledge_sources.py -k samba` (also in CI).
