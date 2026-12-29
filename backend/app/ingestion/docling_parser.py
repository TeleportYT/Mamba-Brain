"""Docling: layout-aware parsing for the knowledge base, fully offline.

Docling (IBM, MIT licence) reads a PDF's layout with a local model, rebuilds tables with TableFormer and
keeps headings and reading order, so a runbook's IP plan or port table is indexed as a table, not as a run
of numbers. It runs on CPU. Nothing is fetched at run time: the models are downloaded once on the connected
PC into the bundle (`models/docling`, by `python -m app.ingestion.docling_parser --download DIR`) and read
from MAMBA_DOCLING_MODELS; remote services and plugins stay disabled.

If Docling isn't installed (INSTALL_ML=false), its models are missing, or it fails on a file, parsers.parse
falls back to the built-in parsers.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.ingestion.parsers import ParsedDoc, Section, _stem

log = logging.getLogger("mamba.docling")

# what the bundle downloads: layout + tables (+ RapidOCR for scanned PDFs). No VLMs, no picture/code models.
MODEL_SET = dict(with_layout=True, with_tableformer=True, with_rapidocr=True, with_form_field_classifier=True,
                 with_code_formula=False, with_picture_classifier=False, with_easyocr=False)
SECTION_CHARS = 2500  # start a new section past this, even without a heading

_lock = threading.Lock()
_converter: Any = None
_ocr: Any = None


def status() -> tuple[bool, str]:
    """(usable, why) for the self-check and for routing."""
    s = get_settings()
    if s.docling == "off":
        return False, "MAMBA_DOCLING=off"
    try:
        import docling  # noqa: F401
    except ImportError:
        return False, "Docling is not installed in this image (INSTALL_ML=false)"
    models = Path(s.docling_models)
    if not models.is_dir() or not any(models.iterdir()):
        return False, f"no Docling models in {models} (re-run offline/build-bundle.sh)"
    return True, f"Docling with models from {models}" + (", OCR on" if s.docling_ocr else "")


def handles(ext: str) -> bool:
    s = get_settings()
    formats = {f.strip().lstrip(".").lower() for f in s.docling_formats.split(",") if f.strip()}
    if ext.lstrip(".").lower() not in formats:
        return False
    ok, why = status()
    if not ok and s.docling == "on":
        raise RuntimeError(f"MAMBA_DOCLING=on but {why}")
    return ok


def converter():
    global _converter
    with _lock:
        if _converter is None:
            _converter = _build()
        return _converter


def _build():
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    s = get_settings()
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    opts = PdfPipelineOptions(artifacts_path=s.docling_models)
    opts.do_ocr = s.docling_ocr
    opts.do_table_structure = True
    opts.table_structure_options.do_cell_matching = True
    opts.enable_remote_services = False
    opts.allow_external_plugins = False
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})


def parse(data: bytes, filename: str) -> ParsedDoc:
    from docling.datamodel.base_models import DocumentStream

    name = re.split(r"[\\/]", filename)[-1] or "document"
    result = converter().convert(DocumentStream(name=name, stream=io.BytesIO(data)), raises_on_error=True)
    return to_parsed(result.document, filename)


def ocr(png: bytes) -> str:
    """The text in a picture (a screenshot dropped into the chat), in reading order. Uses the RapidOCR models that
    ship with Docling's, whatever MAMBA_DOCLING_OCR says: that setting is about scanned PDFs in the knowledge base."""
    global _ocr
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, ImageFormatOption

    with _lock:
        if _ocr is None:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            opts = PdfPipelineOptions(artifacts_path=get_settings().docling_models)
            opts.do_ocr, opts.do_table_structure = True, True
            opts.ocr_options = RapidOcrOptions(force_full_page_ocr=True)
            opts.enable_remote_services = False
            opts.allow_external_plugins = False
            _ocr = DocumentConverter(format_options={InputFormat.IMAGE: ImageFormatOption(pipeline_options=opts)})
        result = _ocr.convert(DocumentStream(name="picture.png", stream=io.BytesIO(png)), raises_on_error=True)
    return to_parsed(result.document, "picture.png").full_text


def to_parsed(doc, filename: str) -> ParsedDoc:
    """Docling document -> sections that start at headings, with tables as Markdown and the page number."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "pdf"
    title, heading = "", ""
    sections: list[Section] = []
    buf: list[str] = []
    meta: dict[str, Any] = {}

    def flush():
        if buf:
            sections.append(Section("\n\n".join(buf), {**meta, "parser": "docling"}))
        buf.clear()

    for item, _level in doc.iterate_items():
        kind = type(item).__name__
        prov = getattr(item, "prov", None) or []
        page = getattr(prov[0], "page_no", None) if prov else None
        if kind in ("TitleItem", "SectionHeaderItem"):
            text = (getattr(item, "text", "") or "").strip()
            if kind == "TitleItem" and not title:
                title = text
            flush()
            heading = text
            meta = {"heading": heading} | ({"page": page} if page else {})
            if text:
                buf.append(text)
            continue
        if kind == "TableItem":
            text = item.export_to_markdown(doc=doc).strip()
            meta.setdefault("table", True)
        else:
            text = (getattr(item, "text", "") or "").strip()
        if not text:
            continue
        if not buf:
            meta = ({"heading": heading} if heading else {}) | ({"page": page} if page else {})
        buf.append(text)
        if sum(len(b) for b in buf) > SECTION_CHARS:
            flush()
    flush()
    return ParsedDoc(ext, title or _stem(filename), sections)


def download(out: str) -> None:
    """On the connected PC only: fetch the model set into `out` for the offline bundle."""
    from docling.utils.model_downloader import download_models

    download_models(output_dir=Path(out), progress=True, **MODEL_SET)


def main() -> int:
    ap = argparse.ArgumentParser(description="Docling helper")
    ap.add_argument("--download", metavar="DIR", help="download the offline model set into DIR (connected PC)")
    ap.add_argument("--status", action="store_true", help="say whether Docling is usable here")
    ap.add_argument("files", nargs="*", help="parse these files and print the sections (debugging)")
    a = ap.parse_args()
    if a.download:
        download(a.download)
        print(f"Docling models in {a.download}")
    if a.status or not (a.download or a.files):
        print(status()[1])
    for f in a.files:
        d = parse(Path(f).read_bytes(), f)
        print(f"# {d.title} ({len(d.sections)} sections)")
        for sec in d.sections:
            print(f"--- {sec.meta}\n{sec.text[:800]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
