"""Parsers for on-prem data that isn't a document: device configs, CSV/Excel exports, JSON/YAML, XML and logs.

Each record keeps its column/key names next to the value ("Tenant: ORION; VRF: pay-vrf"), so a keyword search for
a name or value lands on the right row, and the model sees what each value is. Sections are small groups of rows
or lines with their position in `meta` (rows, lines, sheet, key) for the citation.

Secrets are blanked after parsing (app.ingestion.redact, data level) by the indexer, not here, so the leak check
still sees them in files it scans.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

from app.ingestion.parsers import ParsedDoc, Section, _stem, decode_text

TABLE = {".csv", ".tsv", ".xlsx", ".xlsm"}
STRUCT = {".json", ".yaml", ".yml", ".xml"}
CONFIG = {".cfg", ".conf", ".config", ".ini", ".log", ".tf", ".properties", ".text"}
DATA = TABLE | STRUCT | CONFIG
ROWS_PER_SECTION = 15
LINES_PER_SECTION = 60
MAX_SECTIONS = 1500  # ~1.8 M characters per file: enough for an export, bounded for embedding time
MAX_LOG_LINES = 20_000  # logs keep their most recent lines


def parse_data(ext: str, data: bytes, filename: str) -> ParsedDoc:
    fn = {".csv": parse_csv, ".tsv": parse_csv, ".xlsx": parse_xlsx, ".xlsm": parse_xlsx, ".json": parse_json,
          ".yaml": parse_yaml, ".yml": parse_yaml, ".xml": parse_xml}.get(ext, parse_config)
    doc = fn(data, filename)
    if len(doc.sections) > MAX_SECTIONS:
        doc.sections = doc.sections[:MAX_SECTIONS]
        doc.sections.append(Section(f"(file truncated after {MAX_SECTIONS} sections)", {"truncated": "yes"}))
    return doc


# ---------------------------------------------------------------- tables --- #
def _cell(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v)).strip() if v is not None else ""


def _records(header: list[str], rows, where: dict[str, str] | None = None) -> list[Section]:
    header = [h or f"col{i + 1}" for i, h in enumerate(header)]
    sections, buf, first, n = [], [], 0, 0
    for n, row in enumerate(rows, 1):
        cells = [_cell(v) for v in row]
        if not any(cells):
            continue
        rec = "; ".join(f"{h}: {c}" for h, c in zip(header, cells, strict=False) if c)
        if len(cells) > len(header):
            rec += "; " + "; ".join(c for c in cells[len(header):] if c)
        first = first or n
        buf.append(rec)
        if len(buf) >= ROWS_PER_SECTION:
            sections.append(Section("\n".join(buf), {**(where or {}), "rows": f"{first}-{n}"}))
            buf, first = [], 0
    if buf:
        sections.append(Section("\n".join(buf), {**(where or {}), "rows": f"{first}-{n}"}))
    return sections


def parse_csv(data: bytes, filename: str = "") -> ParsedDoc:
    text = decode_text(data)
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if filename.lower().endswith(".tsv") else csv.excel
    rows = csv.reader(io.StringIO(text), dialect)
    header = [_cell(h) for h in next(rows, [])]
    return ParsedDoc(filename.rsplit(".", 1)[-1].lower() or "csv", _stem(filename),
                     _records(header, rows) or [Section("")])


def parse_xlsx(data: bytes, filename: str = "") -> ParsedDoc:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sections = []
    for ws in wb.worksheets:
        rows = ws.iter_rows(values_only=True)
        header: list[str] = []
        for r in rows:  # first non-empty row is the header
            if any(c not in (None, "") for c in r):
                header = [_cell(c) for c in r]
                break
        sections += _records(header, rows, {"sheet": ws.title})
    wb.close()
    return ParsedDoc("xlsx", _stem(filename), sections or [Section("")])


# ------------------------------------------------------ JSON / YAML / XML --- #
def _flat(o: Any, prefix: str = "") -> list[str]:
    if isinstance(o, dict):
        out = []
        for k, v in o.items():
            out += _flat(v, f"{prefix}.{k}" if prefix else str(k))
        return out
    if isinstance(o, list):
        if all(not isinstance(v, dict | list) for v in o):
            return [f"{prefix}: {', '.join(_cell(v) for v in o)}"] if o else []
        out = []
        for i, v in enumerate(o):
            out += _flat(v, f"{prefix}[{i}]")
        return out
    return [f"{prefix}: {_cell(o)}"] if prefix else [_cell(o)]


def _structured(doc_type: str, obj: Any, filename: str) -> ParsedDoc:
    sections: list[Section] = []
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj):
        # an export: a list of records, one line each
        lines = ["; ".join(_flat(x)) for x in obj]
        for i in range(0, len(lines), ROWS_PER_SECTION):
            sections.append(Section("\n".join(lines[i:i + ROWS_PER_SECTION]),
                                    {"rows": f"{i + 1}-{min(i + ROWS_PER_SECTION, len(lines))}"}))
    elif isinstance(obj, dict):
        for k, v in obj.items():  # one section per top-level key, split when long
            lines = _flat(v, str(k))
            for i in range(0, len(lines), LINES_PER_SECTION):
                sections.append(Section("\n".join(lines[i:i + LINES_PER_SECTION]), {"key": str(k)[:120]}))
    else:
        lines = _flat(obj)
        for i in range(0, len(lines), LINES_PER_SECTION):
            sections.append(Section("\n".join(lines[i:i + LINES_PER_SECTION])))
    return ParsedDoc(doc_type, _stem(filename), sections or [Section("")])


def parse_json(data: bytes, filename: str = "") -> ParsedDoc:
    text = decode_text(data)
    try:
        return _structured("json", json.loads(text), filename)
    except json.JSONDecodeError:  # JSON lines (one object per line), else plain text
        try:
            return _structured("json", [json.loads(ln) for ln in text.splitlines() if ln.strip()], filename)
        except json.JSONDecodeError:
            return parse_config(data, filename)


def parse_yaml(data: bytes, filename: str = "") -> ParsedDoc:
    import yaml

    try:
        docs = [d for d in yaml.safe_load_all(decode_text(data)) if d is not None]
    except yaml.YAMLError:
        return parse_config(data, filename)
    return _structured("yaml", docs[0] if len(docs) == 1 else docs, filename)


def parse_xml(data: bytes, filename: str = "") -> ParsedDoc:
    from lxml import etree

    try:
        root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False))
    except etree.XMLSyntaxError:
        return parse_config(data, filename)
    lines = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        tag = etree.QName(el).localname
        attrs = " ".join(f"{etree.QName(k).localname}={v}" for k, v in el.attrib.items())
        txt = _cell(el.text)
        if attrs or txt:
            lines.append(f"{tag}{' [' + attrs + ']' if attrs else ''}{': ' + txt if txt else ''}")
    sections = [Section("\n".join(lines[i:i + LINES_PER_SECTION]),
                        {"lines": f"{i + 1}-{min(i + LINES_PER_SECTION, len(lines))}"})
                for i in range(0, len(lines), LINES_PER_SECTION)]
    return ParsedDoc("xml", _stem(filename), sections or [Section("")])


# ------------------------------------------------------- configs and logs --- #
def parse_config(data: bytes, filename: str = "") -> ParsedDoc:
    """Device configs, INI files and logs: blocks of lines that keep a stanza (an unindented line and the
    indented lines under it) together, split at `!`, `#` or blank separators."""
    lines = decode_text(data).splitlines()
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    start = 0
    if ext == "log" and len(lines) > MAX_LOG_LINES:
        start = len(lines) - MAX_LOG_LINES
        lines = lines[start:]
    sections, buf, first = [], [], 0
    for i, ln in enumerate(lines, start + 1):
        sep = ln.strip() in ("", "!", "#", "exit", "end", "---")
        new_stanza = ln[:1] not in (" ", "\t", "") and len(buf) >= LINES_PER_SECTION
        if buf and (len(buf) >= LINES_PER_SECTION * 2 or new_stanza or (sep and len(buf) >= LINES_PER_SECTION // 3)):
            sections.append(Section("\n".join(buf), {"lines": f"{first}-{i - 1}"}))
            buf = []
        if sep and not buf:
            continue
        if not buf:
            first = i
        buf.append(ln.rstrip())
    if buf:
        sections.append(Section("\n".join(buf), {"lines": f"{first}-{start + len(lines)}"}))
    return ParsedDoc(ext, _stem(filename), sections or [Section("")])
