"""PDF parsing: the built-in text-layer fallback everywhere, and real Docling where it is installed with its
models (the CI `docling` job sets MAMBA_DOCLING_MODELS after downloading them)."""

import os
from types import SimpleNamespace

import pytest

from app import selfcheck
from app.config import get_settings
from app.ingestion import docling_parser
from app.ingestion.parsers import SUPPORTED, parse, parse_pdf
from app.ingestion.pdfgen import sample_pdf


@pytest.fixture
def docling_setting(monkeypatch):
    def set_(mode="auto", models=None, formats="pdf"):
        s = get_settings()
        monkeypatch.setattr(s, "docling", mode)
        monkeypatch.setattr(s, "docling_formats", formats)
        if models is not None:
            monkeypatch.setattr(s, "docling_models", models)
    return set_


def test_pdf_fallback_keeps_text_pages_and_title(docling_setting, tmp_path):
    docling_setting("auto", models=str(tmp_path / "none"))
    assert ".pdf" in SUPPORTED
    d = parse("share/runbooks/dc1.pdf", sample_pdf())
    assert d.doc_type == "pdf" and d.title == "DC1 Fabric Runbook" and d.language == "en"
    assert d.sections[0].meta == {"page": 1}
    assert "dc1-leaf-102" in d.full_text and "10.10.1.102" in d.full_text and "Escalation" in d.full_text


def test_scanned_pdf_says_why():
    blank = sample_pdf(title="x", rows=[[" "]]).replace(b"Tj", b"Tz")  # no text drawn
    with pytest.raises(ValueError, match="no text layer"):
        parse_pdf(blank, "scan.pdf")


def test_docling_routing(docling_setting, tmp_path):
    docling_setting("off")
    assert not docling_parser.handles(".pdf")
    docling_setting("auto", models=str(tmp_path / "none"))
    assert not docling_parser.handles(".docx")  # not in MAMBA_DOCLING_FORMATS
    ok, why = docling_parser.status()
    if not ok:  # INSTALL_ML=false or no models: auto falls back, on refuses loudly
        assert not docling_parser.handles(".pdf")
        docling_setting("on", models=str(tmp_path / "none"))
        with pytest.raises(RuntimeError, match="MAMBA_DOCLING=on"):
            docling_parser.handles(".pdf")


def test_docling_failure_falls_back(docling_setting, monkeypatch):
    docling_setting("auto")
    monkeypatch.setattr(docling_parser, "handles", lambda ext: True)

    def boom(data, filename):
        raise RuntimeError("layout model crashed")

    monkeypatch.setattr(docling_parser, "parse", boom)
    d = parse("dc1.pdf", sample_pdf())
    assert "10.10.1.101" in d.full_text and "parser" not in d.sections[0].meta


class _Item(SimpleNamespace):
    pass


def _kind(name, **kw):
    cls = type(name, (_Item,), {})
    return cls(**kw)


def test_sections_split_at_headings_with_tables_and_pages():
    page = lambda n: [SimpleNamespace(page_no=n)]  # noqa: E731
    table = _kind("TableItem", prov=page(1))
    table.export_to_markdown = lambda doc: "| Device | Role |\n|---|---|\n| dc1-leaf-101 | leaf |"
    items = [_kind("TitleItem", text="DC1 Fabric Runbook", prov=page(1)),
             _kind("SectionHeaderItem", text="1. Management addresses", prov=page(1)),
             _kind("TextItem", text="Every node has an OOB address.", prov=page(1)),
             table,
             _kind("SectionHeaderItem", text="2. Escalation", prov=page(2)),
             _kind("TextItem", text="Open a P1.", prov=page(2))]
    doc = SimpleNamespace(iterate_items=lambda: [(i, 1) for i in items])
    d = docling_parser.to_parsed(doc, "share/dc1.pdf")
    assert d.title == "DC1 Fabric Runbook" and d.doc_type == "pdf"
    mgmt = next(s for s in d.sections if s.meta.get("heading") == "1. Management addresses")
    assert mgmt.meta["page"] == 1 and mgmt.meta["table"] and mgmt.meta["parser"] == "docling"
    assert "| dc1-leaf-101 | leaf |" in mgmt.text and mgmt.text.startswith("1. Management addresses")
    esc = d.sections[-1]
    assert esc.meta == {"heading": "2. Escalation", "page": 2, "parser": "docling"} and "Open a P1." in esc.text


async def test_selfcheck_reports_docling(docling_setting, tmp_path):
    docling_setting("auto", models=str(tmp_path / "none"))
    if docling_parser.status()[0]:
        pytest.skip("Docling installed here; covered by test_real_docling")
    status, detail, _ = await selfcheck.check_docling()
    assert status == selfcheck.WARN and "built-in" in detail


@pytest.mark.skipif(not os.environ.get("MAMBA_DOCLING_MODELS"), reason="needs Docling and its models (CI docling job)")
async def test_real_docling_keeps_the_table(docling_setting):
    docling_setting("on", models=os.environ["MAMBA_DOCLING_MODELS"])
    assert docling_parser.status()[0], docling_parser.status()[1]
    d = parse("share/runbooks/dc1.pdf", sample_pdf())
    assert any(s.meta.get("parser") == "docling" for s in d.sections), [s.meta for s in d.sections]
    tables = [s for s in d.sections if s.meta.get("table")]
    assert tables, d.full_text
    assert any("dc1-leaf-102" in s.text and "10.10.1.102" in s.text and "|" in s.text for s in tables), d.full_text
    status, detail, data = await selfcheck.check_docling()
    assert status == selfcheck.PASS, (detail, data)


@pytest.mark.skipif(not os.environ.get("MAMBA_DOCLING_MODELS"), reason="needs Docling and its models (CI docling job)")
def test_real_ocr_reads_a_screenshot(docling_setting):
    import io

    from PIL import Image, ImageDraw, ImageFont

    docling_setting("on", models=os.environ["MAMBA_DOCLING_MODELS"])
    im = Image.new("RGB", (1100, 260), "white")
    d = ImageDraw.Draw(im)
    d.text((40, 40), "Ethernet1/12 is down (link-flap)", fill="black", font=ImageFont.load_default(size=40))
    d.text((40, 140), "10.20.30.41 CRC errors 4182", fill="black", font=ImageFont.load_default(size=40))
    out = io.BytesIO()
    im.save(out, "PNG")
    text = docling_parser.ocr(out.getvalue())
    assert "4182" in text and "10.20.30.41" in text and "down" in text, text
