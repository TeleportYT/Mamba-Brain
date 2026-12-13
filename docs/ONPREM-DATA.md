# Teaching The Watcher on-prem data

The Watcher already indexes the SMB share and the Mamba-Knowledge pack. Use the **import folder** for anything
else you bring into the closed network: team documents, device configs, CSV/Excel/JSON/YAML exports, XML and logs.

## 1. Put the data in `./imports`

The folder sits next to `docker-compose.yml` on the server (`install.sh` creates it). It is mounted read-only at
`/imports` and never put in git. Organise it however you like:

```
imports/
  glossary.yaml                 # what the site's names mean (section 3)
  storage/
    _mamba.yaml                 # owner: storage team
    orion/
      _mamba.yaml               # tenant: ORION, environment: PROD-A
      volumes.xlsx
      replication-runbook.docx
  network/
    _mamba.yaml                 # site: DC1
    configs/leaf-301.cfg
```

| Kind | Extensions |
|---|---|
| Documents | .docx .pptx .vsdx .pdf .txt .md |
| Tables | .csv .tsv .xlsx .xlsm (each row keeps its column names: `Volume: vol-pay-01; Replication: sync`) |
| Structured | .json (also JSON lines) .yaml .yml .xml |
| Configs and logs | .cfg .conf .config .ini .tf .properties .log (logs keep their newest 20,000 lines) |

Data files over 40 MB are skipped. Split them, or keep only the recent part. Hidden files and `~$` Office lock
files are ignored.

**Secrets are blanked before indexing.** Passwords, enable secrets, SNMP communities, keys and pre-shared keys
in configs and exports, private keys, tokens and password hashes are removed from everything. The text becomes
`<redacted>` and the key word stays.

## 2. Label folders with `_mamba.yaml`

Each file is labelled with the scope of its folder. A sub-folder inherits the labels and can override them.

```yaml
site: DC1
environment: PROD-A
tenant: ORION
network: pay-vrf
application: card-switch
owner: storage team
tags: [pci, tier1]
```

The labels go on every chunk and are written into its text, for example
`[scope] environment: PROD-A; tenant: ORION`. Answers cite them, and keyword search finds a file by its tenant or
environment even if the file never says it. A Markdown page can put the same keys in its front matter.

## 3. Explain the site's names in `glossary.yaml`

Environment, network, application and tenant names carry meaning that no embedding model knows. Many of them
also have no digit, so plain keyword ranking treats them like ordinary words. List them once:

```yaml
terms:
  - name: ORION
    kind: tenant            # tenant | environment | network | application | site | other
    meaning: Payments platform tenant, card processing, PCI scope
    aliases: [ORN]
  - name: PROD-A
    kind: environment
    meaning: Production in the north data centre
  - name: core
    kind: other
    meaning: The core switching layer
    public: true            # a generic word: not added to the leak denylist
```

A glossary can also be a CSV with the columns `name,kind,meaning,aliases` (aliases separated by `;`). Every
`glossary.yaml/.yml/.csv` anywhere in `imports/` is read, so each team can keep its own.

What the glossary changes:

* **The name counts as an exact match.** When a question names a term or one of its aliases, chunks that hold
  it lead the results. Files labelled with it come first, then files that only mention it.
* **The meaning is searched too.** "Volumes of the payments tenant" finds ORION's files without naming ORION.
* **Answers see the meaning.** The Watcher gets the matching glossary lines with its evidence.
* **Names don't leak.** On-prem, every name and alias is added to the leak-check denylist, so the contract
  report that leaves the site is withheld if one appears in it.

## 4. Check, index, try

```bash
docker compose exec backend python -m app.ingest --check     # folders, labels, file types, glossary problems
docker compose exec backend python -m app.ingest             # index now (or wait for the sync job / Run now)
docker compose exec backend python -m app.ingest --find "which volumes does ORION replicate"
```

`--find` shows the top passages with their labels and why each matched (`exact`, `keyword`, `semantic`, `both`).
Its output names local files, so it stays on the server like the data. Only changed files are re-indexed. A
changed `_mamba.yaml` or glossary meaning re-indexes the files it labels. A file removed from `imports/` is
removed from the index at the next sync.

## Why keyword and vector search together

Search is hybrid: Postgres full-text (keyword) plus bge-m3 vectors (meaning), merged by rank.

* **Keyword search** is best at exact strings: fault codes, hostnames, volume names, CLI lines, and the site
  names in the glossary.
* **Vector search** finds passages worded differently from the question. It also matches a Hebrew question to
  an English document.

Keyword-only search would lose both of those. The glossary covers the one thing neither side can know alone,
what your names mean.
