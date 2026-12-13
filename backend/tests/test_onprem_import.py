"""On-prem import folder: data parsers, secret redaction, folder scope, the site glossary and name-aware search.

The fixture folder holds synthetic names only (ORION, HELIX, PROD-A, STORNET)."""

import io
import os
import shutil
import time
from pathlib import Path

import pytest

from app.config import get_settings
from app.db import session_scope
from app.ingestion import glossary
from app.ingestion.data_parsers import parse_config
from app.ingestion.embedder import query_terms, search
from app.ingestion.onprem import ImportSource
from app.ingestion.parsers import parse
from app.ingestion.redact import redact
from app.ingestion.smb_watcher import SAMPLE_DOCS, LocalSource, MultiSource, index_once

FIX = Path(__file__).parent / "fixtures" / "onprem-import"
SECRETS = ("Hunter2Orion", "Hunter2Helix", "Wr1teC0mmunity", "TrapC0mmunity", "AppC0mmunityX",
           "hx5rVt7rPNoS4wqbXKX7m0", "0822455D0A16")


@pytest.fixture
def imports(monkeypatch):
    monkeypatch.setattr(get_settings(), "import_dir", str(FIX))
    glossary.reset()
    yield ImportSource(FIX)
    glossary.reset()


# ------------------------------------------------------------- parsing --- #
def test_csv_rows_keep_column_names():
    d = parse("volumes.csv", (FIX / "storage" / "orion" / "volumes.csv").read_bytes())
    assert d.doc_type == "csv" and d.sections[0].meta == {"rows": "1-2"}
    assert "Volume: vol-pay-01; Size GB: 2048; Replication: sync" in d.sections[0].text


def test_xlsx_sheets_become_records():
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Arrays"
    ws.append([None])
    ws.append(["Array", "Site", "Firmware"])
    ws.append(["array-n1", "north", "6.4.2"])
    buf = io.BytesIO()
    wb.save(buf)
    d = parse("arrays.xlsx", buf.getvalue())
    assert d.doc_type == "xlsx"
    assert d.sections[0].meta["sheet"] == "Arrays"
    assert d.sections[0].text == "Array: array-n1; Site: north; Firmware: 6.4.2"


def test_json_yaml_xml_are_flattened():
    d = parse("inventory.json", (FIX / "apps" / "inventory.json").read_bytes())
    assert "app: card-switch; tenant: ORION; vip: 10.20.1.10" in d.sections[0].text
    y = parse("cfg.yaml", b"fabric:\n  name: north\n  leafs: [leaf-1, leaf-2]\nvrfs:\n  - name: pay\n")
    assert y.doc_type == "yaml"
    assert [s.meta["key"] for s in y.sections] == ["fabric", "vrfs"]
    assert "fabric.leafs: leaf-1, leaf-2" in y.sections[0].text and "vrfs[0].name: pay" in y.sections[1].text
    x = parse("dev.xml", b"<devices><device name='leaf-1' role='leaf'><os>6.0</os></device></devices>")
    assert "device [name=leaf-1 role=leaf]" in x.full_text and "os: 6.0" in x.full_text


def test_config_keeps_stanzas_and_logs_keep_recent_lines():
    cfg = "\n".join(["hostname x", "!"] + [f"interface Eth1/{i}\n description port {i}\n!" for i in range(80)])
    d = parse_config(cfg.encode(), "x.cfg")
    assert len(d.sections) > 1 and all(s.meta["lines"] for s in d.sections)
    for s in d.sections:  # never splits an interface from its description
        assert not s.text.startswith(" description")
    log = "\n".join(f"line {i}" for i in range(25_000)).encode()
    lg = parse_config(log, "syslog.log")
    assert "line 24999" in lg.full_text and "line 10 " not in lg.full_text + " "


def test_redaction():
    cfg = redact((FIX / "network" / "leaf-301.cfg").read_text(), data=True)
    for s in SECRETS:
        assert s not in cfg
    assert "crypto key generate rsa modulus 2048" in cfg and "key chain BGP-KEYS" in cfg and " key 1\n" in cfg
    assert "snmp-server community <redacted> RW" in cfg
    assert redact('{"password": "abc12345"}', data=True) == '{"password": "<redacted>"}'
    # documents keep prose; only unmistakable secrets go
    prose = "The password policy requires a change every 90 days"
    assert redact(prose) == prose
    assert "<redacted>" in redact("hash $6$saltsalt$abcdefghijklmnopqrstuv")


# --------------------------------------------------------------- scope --- #
def test_import_source_scope_and_skips(imports):
    files = {Path(f.path).relative_to(FIX).as_posix() for f in imports.walk()}
    assert "apps/tool.exe" not in files and not any(f.endswith("_mamba.yaml") for f in files)
    assert {"glossary.yaml", "network/leaf-301.cfg", "storage/orion/volumes.csv", "apps/notes.md"} <= files
    sc = imports.scope(str(FIX / "storage" / "orion" / "volumes.csv"))
    assert sc == {"owner": "storage team", "network": "STORNET", "tenant": "ORION", "environment": "PROD-A"}
    assert imports.scope(str(FIX / "network" / "leaf-301.cfg")) == {}


# ------------------------------------------------------------ glossary --- #
def test_glossary_yaml_csv_and_matching(tmp_path):
    g = glossary.load([FIX / "glossary.yaml"])
    assert [t.name for t in g.find("volumes of orn in prod-a")] == ["ORION", "PROD-A"]
    assert g.find("ORIONX and PROD-AB") == []  # whole tokens only
    assert g.get("orn").name == "ORION" and g.meaning_of("HELIX").startswith("Human resources")
    csv = "name,kind,meaning,aliases\nKESTREL,application,Billing app,KST;kes\n,x,y,\n"
    (tmp_path / "glossary.csv").write_text(csv)
    g2 = glossary.load([tmp_path / "glossary.csv"])
    assert g2.terms[0].aliases == ["KST", "kes"] and g2.terms[0].kind == "application"
    assert g2.errors == ["glossary.csv: entry 2 has no name"]


def test_query_terms_make_site_names_one_identifier():
    g = glossary.load([FIX / "glossary.yaml"])
    terms, variants = query_terms("replication of PROD-A volumes", g.find("replication of PROD-A volumes"))
    assert terms[0] == "prod-a" and "prod" not in terms and variants["prod-a"] == ["prod-a"]
    terms, variants = query_terms("ORN arrays", g.find("ORN arrays"))
    assert terms[0] == "orion" and variants["orion"] == ["orion", "orn"] and "orn" not in terms[1:]


def test_glossary_names_join_the_leak_denylist(imports):
    from app.leakcheck import load_denylist, scan_text

    deny = load_denylist("/nonexistent")
    assert scan_text("report: tenant orion ok", deny)
    assert scan_text("alias ORN here", deny)
    assert not scan_text("the core layer is fine", deny)  # public: true
    assert not scan_text("orionx", deny)


# -------------------------------------------------------------- search --- #
@pytest.fixture
async def indexed(imports):
    async with session_scope() as s:
        await index_once(s, MultiSource([LocalSource(SAMPLE_DOCS), imports]))
    yield
    async with session_scope() as s:  # leave the shared test DB as the other tests expect it
        await index_once(s, LocalSource(SAMPLE_DOCS))


async def test_no_secret_reaches_the_index(indexed):
    from sqlmodel import select

    from app.models import DocChunk

    async with session_scope() as s:
        texts = [c.text for c in (await s.exec(select(DocChunk))).all()]
    assert texts and not [t for t in texts for sec in SECRETS if sec in t]


async def test_scope_is_on_the_chunk_and_in_its_text(indexed):
    async with session_scope() as s:
        hits = await search(s, "vol-pay-01", k=3)
    h = hits[0]
    assert h.path.endswith("orion/volumes.csv") and h.via == "exact"
    assert h.meta["tenant"] == "ORION" and h.meta["rows"] == "1-2"
    assert h.text.startswith("[scope] environment: PROD-A; tenant: ORION; network: STORNET; owner: storage team\n")


async def test_site_name_ranks_its_own_files_first(indexed):
    async with session_scope() as s:
        helix = await search(s, "which volumes does HELIX replicate", k=4)
        orion = await search(s, "which volumes does ORN replicate", k=4)  # by alias
    assert helix[0].path.endswith("helix/volumes.csv") and helix[0].via == "exact"
    assert orion[0].via == "exact" and "ORION" in orion[0].text
    assert not any(h.path.endswith("helix/volumes.csv") for h in orion[:2])


async def test_meaning_finds_the_name(indexed):
    # the question never says ORION: the glossary meaning ("payments") and the scoped embedding carry it
    async with session_scope() as s:
        hits = await search(s, "payments tenant card processing volumes", k=5)
    assert any("ORION" in h.text for h in hits[:3])


async def test_relabelling_a_folder_reindexes_its_files(tmp_path, monkeypatch):
    root = tmp_path / "imports"
    shutil.copytree(FIX / "storage", root / "storage")
    shutil.copy(FIX / "glossary.yaml", root / "glossary.yaml")
    monkeypatch.setattr(get_settings(), "import_dir", str(root))
    glossary.reset()
    src = ImportSource(root)
    try:
        async with session_scope() as s:
            first = await index_once(s, MultiSource([LocalSource(SAMPLE_DOCS), src]))
            again = await index_once(s, MultiSource([LocalSource(SAMPLE_DOCS), src]))
            assert first.indexed >= 3 and again.indexed == 0
            sf = root / "storage" / "helix" / "_mamba.yaml"
            sf.write_text("tenant: HELIX\nenvironment: LAB\n")
            later = time.time() + 5
            os.utime(sf, (later, later))
            st = await index_once(s, MultiSource([LocalSource(SAMPLE_DOCS), src]))
            assert st.indexed == 1
            hits = await search(s, "vol-hr-01", k=1)
            assert hits[0].meta["environment"] == "LAB"
    finally:
        glossary.reset()
        async with session_scope() as s:
            await index_once(s, LocalSource(SAMPLE_DOCS))


def test_ingest_check(imports, capsys):
    from app.ingest import main

    assert main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "glossary: 5 terms" in out and "storage/orion/" in out and "tenant: ORION" in out
    assert "skipped 1 files" in out and "OK" in out
