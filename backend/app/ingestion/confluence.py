"""Confluence pages, read from what Confluence saves: space exports and single-page exports.

What is understood (all read-only, from bytes):

  .zip    a space export. HTML export (one .html per page, index.html, attachments/) or XML export
          (entities.xml: the current version of every page and blog post; history, drafts and trash are skipped).
          One file in the index; each page is its own sections with the page title in the heading path.
          A .zip that is not a Confluence export is skipped quietly.
  .html   one exported page (from an unzipped HTML export) or any saved web page. Confluence chrome
  .htm    (breadcrumbs, "Created by", attachments list, footer) is left out.
  .doc    Confluence "Export to Word" (really a MIME web archive). An old binary Word .doc is skipped quietly
  .mht    (save it as .docx to have it read).
  .mhtml

Page bodies in Confluence storage format (XML export and the REST connector) are turned into plain text with
the same rules: headings split sections, tables become "a | b | c" rows, code blocks keep their text, panels and
expand macros keep their content, images and attachments are left out.
"""

from __future__ import annotations

import email
import html as htmllib
import io
import logging
import re
import zipfile
from collections.abc import Iterable
from email import policy
from typing import Any

from lxml import etree
from lxml import html as lhtml

from app.ingestion.parsers import ParsedDoc, Section, _stem, decode_text

log = logging.getLogger("mamba.confluence")

FORMATS = {".zip", ".html", ".htm", ".doc", ".mht", ".mhtml"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = {"p", "div", "li", "pre", "blockquote", "tr", "dt", "dd", "section", "article", "table", "ul", "ol",
          "ac:structured-macro", "ac:rich-text-body", "ac:plain-text-body", "ac:task", "br", "hr"}
SKIP = {"script", "style", "head", "noscript", "svg", "img", "ac:image", "ri:attachment", "ac:parameter",
        "ac:placeholder", "template"}
# Confluence page chrome in an HTML export
CHROME_IDS = {"breadcrumb-section", "breadcrumbs", "footer", "main-header", "title-heading", "page-metadata",
              "attachments", "comments-section", "likes-and-labels-container", "page-children"}
CHROME_CLASSES = {"page-metadata", "pageSection", "breadcrumb-section", "footer-body", "pageSectionHeader",
                  "greybox", "aui-nav"}
MAX_PAGES = 20000
MAX_SECTION = 6000


# ------------------------------------------------------------------ text --- #
def _tag(el) -> str:
    t = el.tag if isinstance(el.tag, str) else ""
    return t.lower()


def _is_chrome(el) -> bool:
    if el.get("id") in CHROME_IDS:
        return True
    cls = set((el.get("class") or "").split())
    return bool(cls & CHROME_CLASSES)


def _cdata_to_text(xhtml: str) -> str:
    """The HTML parser drops CDATA (code macro bodies live in it): escape it into ordinary text first."""
    return re.sub(r"<!\[CDATA\[(.*?)\]\]>", lambda m: htmllib.escape(m.group(1), quote=False), xhtml, flags=re.S)


def _sections_from_tree(root, base: dict[str, Any], top: list[str]) -> list[Section]:
    """Walk an element tree into sections: a new section at each heading, text joined with line breaks at
    block boundaries, table rows as cells joined by ' | '."""
    sections: list[Section] = []
    stack: list[tuple[int, str]] = []
    buf: list[str] = []
    line: list[str] = []

    def end_line() -> None:
        s = re.sub(r"[ \t ]+", " ", "".join(line)).strip()
        line.clear()
        if s:
            buf.append(s)

    def flush() -> None:
        end_line()
        text = "\n".join(buf).strip()
        buf.clear()
        if not text:
            return
        path = top + [h for _, h in stack]
        if stack:
            text = f"{stack[-1][1]}\n{text}"
        meta = dict(base)
        if path:
            meta["heading"] = " > ".join(path)[:300]
        while len(text) > MAX_SECTION:  # very long pages without headings: cut on a line break
            cut = text.rfind("\n", 0, MAX_SECTION)
            cut = cut if cut > MAX_SECTION // 2 else MAX_SECTION
            sections.append(Section(text[:cut].strip(), dict(meta)))
            text = text[cut:].strip()
        if text:
            sections.append(Section(text, meta))

    def walk(el) -> None:
        t = _tag(el)
        if not t or t in SKIP or _is_chrome(el):
            if el.tail:
                line.append(el.tail)
            return
        if t in HEADINGS:
            flush()
            head = re.sub(r"\s+", " ", el.text_content()).strip()
            level = int(t[1])
            while stack and stack[-1][0] >= level:
                stack.pop()
            if head:
                stack.append((level, head))
            if el.tail:
                line.append(el.tail)
            return
        if t == "tr":
            end_line()
            cells = [re.sub(r"\s+", " ", c.text_content()).strip() for c in el if _tag(c) in ("td", "th")]
            cells = [c for c in cells if c]
            if cells:
                buf.append(" | ".join(cells))
            if el.tail:
                line.append(el.tail)
            return
        if t == "pre" or (t == "ac:plain-text-body"):
            end_line()
            code = el.text_content().strip("\n")
            if code.strip():
                buf.append(code)
            if el.tail:
                line.append(el.tail)
            return
        block = t in BLOCKS
        if block:
            end_line()
        if t == "li":
            line.append("- ")
        if t == "ac:structured-macro":  # keep a panel's title: "Warning", "Note", "Expand: Rollback steps"
            title = next((p.text_content().strip() for p in el if _tag(p) == "ac:parameter"
                          and p.get("ac:name") in ("title",)), "")
            if title:
                buf.append(title)
        if el.text:
            line.append(el.text)
        for child in el:
            walk(child)
        if block:
            end_line()
        if el.tail:
            line.append(el.tail)

    walk(root)
    flush()
    return sections


def _parse_html_tree(text: str):
    try:
        return lhtml.document_fromstring(text)
    except (etree.ParserError, ValueError):
        return None


def storage_sections(title: str, storage: str, base: dict[str, Any]) -> list[Section]:
    """A page body in Confluence storage format (XHTML with ac:/ri: macros) as sections under `title`."""
    if not storage.strip():
        return []
    tree = _parse_html_tree(f"<html><body>{_cdata_to_text(storage)}</body></html>")
    if tree is None:
        return []
    body = tree.find("body")
    return _sections_from_tree(body if body is not None else tree, base, [title] if title else [])


# ------------------------------------------------------- one HTML page ---- #
def _page_title(tree) -> tuple[str, str]:
    """(space, page title) from a Confluence export page; a plain page gives ("", <title>)."""
    el = tree.find(".//*[@id='title-text']")
    raw = re.sub(r"\s+", " ", el.text_content()).strip() if el is not None else ""
    if not raw:
        t = tree.find(".//title")
        raw = re.sub(r"\s+", " ", t.text_content()).strip() if t is not None else ""
    if " : " in raw:
        space, page = raw.split(" : ", 1)
        return space.strip(), page.strip()
    return "", raw


def _modified(tree) -> str:
    el = tree.find(".//*[@class='page-metadata']")
    if el is None:
        return ""
    m = re.search(r"last (?:modified|updated)(?: by .+?)? on (.+)", re.sub(r"\s+", " ", el.text_content()))
    return m.group(1).strip()[:40] if m else ""


def is_confluence_html(text: str) -> bool:
    head = text[:200000]
    return ('id="main-content"' in head and ("wiki-content" in head or 'id="title-text"' in head)) \
        or "confluence" in head[:5000].lower() and 'id="main-content"' in head


def html_page_sections(text: str, filename: str) -> tuple[str, str, list[Section]]:
    """(space, title, sections) of one HTML page. Only Confluence's main content when it is an export."""
    tree = _parse_html_tree(text)
    if tree is None:
        return "", _stem(filename), []
    space, title = _page_title(tree)
    title = title or _stem(filename)
    main = tree.find(".//*[@id='main-content']")
    base: dict[str, Any] = {"source": "confluence"} if main is not None else {}
    if space:
        base["space"] = space
    if (mod := _modified(tree)):
        base["updated"] = mod
    root = main if main is not None else (tree.find("body") if tree.find("body") is not None else tree)
    return space, title, _sections_from_tree(root, base, [])


def parse_html(data: bytes, filename: str = "") -> ParsedDoc:
    text = decode_text(data)
    space, title, sections = html_page_sections(text, filename)
    kind = "confluence" if any(s.meta.get("source") == "confluence" for s in sections) or space else "html"
    return ParsedDoc(kind, title, sections or [Section("")])


# ------------------------------------------------- Word / web archive ---- #
def _mime_html(data: bytes) -> str | None:
    """The HTML part of a MIME web archive (Confluence 'Export to Word', .mht/.mhtml)."""
    head = data[:4096].lstrip()
    if not (head.startswith((b"Date:", b"MIME-Version", b"From:", b"Message-ID", b"Content-Type", b"Subject:"))
            or b"MIME-Version:" in head[:1024]):
        return None
    msg = email.message_from_bytes(data, policy=policy.default)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            cs = part.get_content_charset() or "utf-8"
            try:
                return payload.decode(cs, errors="replace")
            except LookupError:
                return payload.decode("utf-8", errors="replace")
    return None


def parse_web_archive(data: bytes, filename: str = "") -> ParsedDoc:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    html_text = _mime_html(data)
    if html_text is None and data.lstrip()[:200].lower().startswith((b"<html", b"<!doctype")):
        html_text = decode_text(data)  # some tools save a page as plain HTML with a .doc name
    if html_text is None:
        # An old binary Word document (or something else): not ours to read. Skip it without an error.
        return ParsedDoc(ext or "doc", f"{_stem(filename)} (not read: save it as .docx)", [])
    space, title, sections = html_page_sections(html_text, filename)
    return ParsedDoc("confluence" if space or sections and sections[0].meta.get("source") else "html",
                     title, sections or [Section("")])


# -------------------------------------------------------- space exports --- #
def _html_export(z: zipfile.ZipFile, names: list[str]) -> ParsedDoc | None:
    pages = [n for n in names if n.lower().endswith((".html", ".htm"))
             and not n.lower().rsplit("/", 1)[-1].startswith("index.") and "/attachments/" not in n.lower()]
    if not pages:
        return None
    space_name = ""
    sections: list[Section] = []
    seen_confluence = False
    for n in sorted(pages)[:MAX_PAGES]:
        try:
            text = decode_text(z.read(n))
        except (KeyError, zipfile.BadZipFile, RuntimeError) as exc:
            log.warning("export page %s unreadable: %s", n, exc)
            continue
        if not is_confluence_html(text):
            continue
        seen_confluence = True
        space, title, secs = html_page_sections(text, n)
        space_name = space_name or space
        for s in secs:
            s.meta["page"] = title
            h = s.meta.get("heading")
            s.meta["heading"] = (f"{title} > {h}" if h else title)[:300]
        sections.extend(secs)
    if not seen_confluence:
        return None
    return ParsedDoc("confluence", f"Confluence: {space_name}" if space_name else "Confluence export",
                     sections or [Section("")])


def _xml_export(xml: bytes) -> ParsedDoc:
    """entities.xml: the current version of each page and blog post, with its body."""
    objects: dict[str, dict[str, Any]] = {}
    bodies: dict[str, str] = {}
    spaces: dict[str, str] = {}
    parser = etree.iterparse(io.BytesIO(xml), events=("end",), tag="object", huge_tree=True,
                             resolve_entities=False, no_network=True)
    for _, obj in parser:
        cls = obj.get("class")
        oid = (obj.findtext("id") or "").strip()
        props = {p.get("name"): p for p in obj.findall("property")}

        def val(name: str, props=props) -> str:
            p = props.get(name)
            return (p.text or "").strip() if p is not None else ""

        def ref(name: str, props=props) -> str:
            p = props.get(name)
            return (p.findtext("id") or "").strip() if p is not None else ""

        if cls in ("Page", "BlogPost"):
            objects[oid] = {"title": val("title"), "status": val("contentStatus") or "current",
                            "original": ref("originalVersion"), "space": ref("space"),
                            "modified": val("lastModificationDate")[:10], "kind": cls}
        elif cls == "BodyContent":
            content = ref("content")
            if content and val("bodyType") in ("", "2"):
                bodies[content] = val("body")
        elif cls == "Space":
            spaces[oid] = val("name") or val("key")
        obj.clear()
    sections: list[Section] = []
    pages = 0
    for oid, o in objects.items():
        if o["original"] or o["status"] not in ("current", "") or oid not in bodies:
            continue  # an old version, a draft or trash
        pages += 1
        if pages > MAX_PAGES:
            break
        base = {"source": "confluence", "page": o["title"]}
        if (sp := spaces.get(o["space"])):
            base["space"] = sp
        if o["modified"]:
            base["updated"] = o["modified"]
        sections.extend(storage_sections(o["title"], bodies[oid], base))
    names = sorted(set(spaces.values()))
    title = f"Confluence: {', '.join(names)}" if names else "Confluence export"
    return ParsedDoc("confluence", title, sections or [Section("")])


def parse_zip(data: bytes, filename: str = "") -> ParsedDoc:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return ParsedDoc("zip", f"{_stem(filename)} (not read: not a zip file)", [])
    with z:
        names = z.namelist()
        ent = next((n for n in names if n.rsplit("/", 1)[-1] == "entities.xml"), None)
        if ent:
            return _xml_export(z.read(ent))
        doc = _html_export(z, names)
        if doc:
            return doc
    return ParsedDoc("zip", f"{_stem(filename)} (not read: not a Confluence export)", [])


def parse(ext: str, data: bytes, filename: str) -> ParsedDoc:
    if ext == ".zip":
        return parse_zip(data, filename)
    if ext in (".html", ".htm"):
        return parse_html(data, filename)
    return parse_web_archive(data, filename)


def summary(doc: ParsedDoc) -> list[str]:
    """Page titles in an export, for the approval preview."""
    out: list[str] = []
    for s in doc.sections:
        p = s.meta.get("page")
        if p and (not out or out[-1] != p):
            out.append(p)
    return out


def pages_of(sections: Iterable[Section]) -> int:
    return len({s.meta.get("page") for s in sections if s.meta.get("page")})
