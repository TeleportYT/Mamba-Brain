"""Document parsers: .docx, .pptx, .vsdx (Visio topology graph), .pdf, .txt (UTF-8 / Windows-1255).

PDFs (and, if configured, .docx/.pptx) go through Docling when it and its offline models are installed
(app.ingestion.docling_parser): tables, headings and reading order survive. Otherwise, or if Docling fails
on a file, the built-in parsers below are used, so a document is never dropped for lack of a model.

All parsers take bytes (never a path) so they work identically on SMB and local
sources, and never write anything back.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

SUPPORTED = {".docx", ".pptx", ".vsdx", ".pdf", ".txt"}
HEBREW = re.compile(r"[֐-׿]")
log = logging.getLogger("mamba.parsers")


@dataclass
class Section:
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDoc:
    doc_type: str
    title: str
    sections: list[Section]
    language: str = ""

    @property
    def full_text(self) -> str:
        return "\n\n".join(s.text for s in self.sections)


def detect_language(text: str) -> str:
    if not text:
        return ""
    heb = len(HEBREW.findall(text))
    letters = sum(1 for ch in text if ch.isalpha())
    if letters == 0:
        return ""
    ratio = heb / letters
    return "he" if ratio > 0.5 else ("mixed" if ratio > 0.1 else "en")


def parse(filename: str, data: bytes) -> ParsedDoc:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    fn = {".docx": parse_docx, ".pptx": parse_pptx, ".vsdx": parse_vsdx, ".pdf": parse_pdf,
          ".txt": parse_txt}.get(ext)
    if fn is None:
        raise ValueError(f"unsupported file type: {ext}")
    doc = None
    from app.ingestion import docling_parser

    if docling_parser.handles(ext):
        try:
            doc = docling_parser.parse(data, filename)
        except Exception as exc:  # a bad file must not stop the sync; fall back to the built-in parser
            log.warning("docling failed on %s (%s); using the built-in parser", filename, exc)
    if doc is None or not doc.full_text.strip():
        doc = fn(data, filename)
    doc.language = detect_language(doc.full_text[:20000])
    return doc


# ------------------------------------------------------------------ docx --- #
def parse_docx(data: bytes, filename: str = "") -> ParsedDoc:
    import docx  # python-docx

    d = docx.Document(io.BytesIO(data))
    sections: list[Section] = []
    heading = ""
    buf: list[str] = []

    def flush():
        if buf:
            sections.append(Section("\n".join(buf), {"heading": heading}))
            buf.clear()

    for p in d.paragraphs:
        t = p.text.strip()
        if not t:
            continue
        style = (p.style.name or "").lower() if p.style is not None else ""
        if style.startswith("heading") or style == "title":
            flush()
            heading = t
            buf.append(f"# {t}")
        else:
            buf.append(t)
    flush()
    for ti, table in enumerate(d.tables):
        rows = []
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            rows.append(" | ".join(cells))
        if rows:
            sections.append(Section("\n".join(rows), {"table": ti + 1}))
    title = (d.core_properties.title or "").strip() or _stem(filename)
    return ParsedDoc("docx", title, sections)


# ------------------------------------------------------------------ pptx --- #
def parse_pptx(data: bytes, filename: str = "") -> ParsedDoc:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    sections: list[Section] = []
    for i, slide in enumerate(prs.slides, start=1):
        parts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = "\n".join(p.text for p in shape.text_frame.paragraphs if p.text.strip())
                if t:
                    parts.append(t)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"[notes] {notes}")
        if parts:
            sections.append(Section("\n".join(parts), {"slide": i}))
    title = (prs.core_properties.title or "").strip() or _stem(filename)
    return ParsedDoc("pptx", title, sections)


# ------------------------------------------------------------------ vsdx --- #
VNS = {"v": "http://schemas.microsoft.com/office/visio/2012/main"}
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def parse_vsdx(data: bytes, filename: str = "") -> ParsedDoc:
    """Extract shapes + connector graph from each Visio page.

    Output is both human-readable edges ("leaf-101 --[eth1/49]--> spine-201")
    and structured meta (nodes/edges) for the topology-aware reasoning step.
    """
    z = zipfile.ZipFile(io.BytesIO(data))
    names = set(z.namelist())
    page_names: dict[str, str] = {}
    if "visio/pages/pages.xml" in names:
        pages_xml = etree.fromstring(z.read("visio/pages/pages.xml"))
        rels = {}
        if "visio/pages/_rels/pages.xml.rels" in names:
            for r in etree.fromstring(z.read("visio/pages/_rels/pages.xml.rels")):
                rels[r.get("Id")] = r.get("Target")
        for pg in pages_xml.findall("v:Page", VNS):
            rel = pg.find("v:Rel", VNS)
            rid = rel.get(f"{{{RNS}}}id") if rel is not None else None
            if rid and rid in rels:
                page_names[rels[rid]] = pg.get("NameU") or pg.get("Name") or rels[rid]

    master_names = _vsdx_masters(z, names)
    sections: list[Section] = []
    for path in sorted(n for n in names if re.fullmatch(r"visio/pages/page\d+\.xml", n)):
        root = etree.fromstring(z.read(path))
        page = page_names.get(path.rsplit("/", 1)[-1], path.rsplit("/", 1)[-1])
        shapes: dict[str, dict] = {}
        for sh in root.iter(f"{{{VNS['v']}}}Shape"):
            sid = sh.get("ID")
            text_el = sh.find("v:Text", VNS)
            text = " ".join("".join(text_el.itertext()).split()) if text_el is not None else ""
            master = master_names.get(sh.get("Master", ""), "")
            props = {}
            for row in sh.findall("v:Section[@N='Property']/v:Row", VNS):
                cell = row.find("v:Cell[@N='Value']", VNS)
                if cell is not None and cell.get("V"):
                    props[row.get("N", "")] = cell.get("V")
            shapes[sid] = {"id": sid, "text": text, "master": master, "props": props}
        # Connects: one row per connector endpoint glued to a shape
        ends: dict[str, dict[str, str]] = {}
        for c in root.iter(f"{{{VNS['v']}}}Connect"):
            frm, to, cell = c.get("FromSheet"), c.get("ToSheet"), c.get("FromCell", "")
            if cell.startswith("Begin"):
                ends.setdefault(frm, {})["a"] = to
            elif cell.startswith("End"):
                ends.setdefault(frm, {})["b"] = to
        edges = []
        for conn_id, e in ends.items():
            a, b = shapes.get(e.get("a", "")), shapes.get(e.get("b", ""))
            if not a or not b:
                continue
            label = shapes.get(conn_id, {}).get("text", "")
            edges.append({"from": _label(a), "to": _label(b), "label": label})
        connector_ids = set(ends)
        nodes = [_label(s) for sid, s in shapes.items() if sid not in connector_ids and _label(s)]
        lines = [f"Visio page: {page}", "Devices/objects: " + ", ".join(sorted(set(nodes)))]
        for e in edges:
            lines.append(f"{e['from']} --[{e['label']}]--> {e['to']}" if e["label"] else f"{e['from']} --> {e['to']}")
        sections.append(Section("\n".join(lines), {"page": page, "nodes": sorted(set(nodes)), "edges": edges}))
    return ParsedDoc("vsdx", _stem(filename), sections)


def _vsdx_masters(z: zipfile.ZipFile, names: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if "visio/masters/masters.xml" in names:
        for m in etree.fromstring(z.read("visio/masters/masters.xml")).findall("v:Master", VNS):
            out[m.get("ID", "")] = m.get("NameU") or m.get("Name") or ""
    return out


def _label(shape: dict) -> str:
    return shape["text"] or shape["props"].get("Name") or shape["props"].get("Hostname") or ""


# ------------------------------------------------------------------- pdf --- #
def parse_pdf(data: bytes, filename: str = "") -> ParsedDoc:
    """Text layer only, one section per page (no layout model, no OCR): the fallback when Docling isn't
    available. A scanned PDF yields no text here and is reported as such."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        title = (pdf.get_metadata_dict().get("Title") or "").strip() or _stem(filename)
        sections = []
        for i in range(len(pdf)):
            page = pdf[i]
            tp = page.get_textpage()
            text = re.sub(r"[ \t]+\n", "\n", tp.get_text_range().replace("\r\n", "\n")).strip()
            tp.close()
            page.close()
            if text:
                sections.append(Section(text, {"page": i + 1}))
    finally:
        pdf.close()
    if not sections:
        raise ValueError("PDF has no text layer (scanned?); enable Docling with OCR (MAMBA_DOCLING_OCR=true)")
    return ParsedDoc("pdf", title, sections)


# ------------------------------------------------------------------- txt --- #
def parse_txt(data: bytes, filename: str = "") -> ParsedDoc:
    text = decode_text(data)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    return ParsedDoc("txt", _stem(filename), [Section(p) for p in paras] or [Section("")])


def decode_text(data: bytes) -> str:
    """UTF-8 (with/without BOM) first, then Windows-1255 for Hebrew notepads,
    then charset-normalizer's best guess."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        t = data.decode("cp1255")
        if HEBREW.search(t):
            return t
    except UnicodeDecodeError:
        pass
    from charset_normalizer import from_bytes

    best = from_bytes(data).best()
    return str(best) if best else data.decode("latin-1", errors="replace")


def _stem(filename: str) -> str:
    base = re.split(r"[\\/]", filename)[-1]
    return base.rsplit(".", 1)[0] if "." in base else base
