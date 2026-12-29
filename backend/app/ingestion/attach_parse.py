"""Turn a file somebody dropped into the chat into text The Watcher can read and search.

* text of any kind (logs, `show tech`, configs, JSON, CSV): kept line by line, with the show commands it holds, the
  time span, how many error-level messages and which ones repeat
* packet captures: app/ingestion/pcap.py (headers only)
* pictures: re-encoded to PNG here; reading them is app/ingestion/vision.py
* PDF and Office files: the same parsers as the knowledge base
* .gz, .zip, .tar, .tgz: the readable files inside, joined

Secrets are blanked (app/ingestion/redact.py) before the text is stored. Everything is size-bounded, so a zip bomb
or a huge capture can't take the server down, and big files are parsed in a separate process."""

from __future__ import annotations

import asyncio
import io
import logging
import multiprocessing
import re
import tarfile
import zipfile
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

from app.ingestion import pcap
from app.ingestion.parsers import decode_text
from app.ingestion.redact import R, redact

log = logging.getLogger("mamba.attachments")

DOCUMENTS = {".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".vsdx"}
MAX_TEXT = 60_000_000  # characters kept per file
MAX_UNPACKED = 200_000_000  # bytes read out of an archive
MAX_MEMBERS = 300
MAX_PIXELS = 40_000_000
PICTURE_SIDE = 2000
ISOLATE_OVER = 1_000_000  # bigger files are parsed outside the web process
TIMEOUT_S = 180


class Unreadable(ValueError):
    """The message is shown to the person who attached the file."""


@dataclass
class Parsed:
    kind: str  # text | capture | image | document
    text: str = ""
    overview: str = ""
    warning: str = ""
    secrets: int = 0
    picture: bytes = b""  # images: the re-encoded PNG


def _ext(name: str) -> str:
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def parse(name: str, data: bytes, tz: str = "UTC") -> Parsed:
    if not data:
        raise Unreadable("the file is empty")
    if pcap.is_capture(data):
        overview, text, warning = pcap.analyse(data, tz)
        return Parsed("capture", _clean(text), _clean(overview), warning)
    if (png := _picture(data)) is not None:
        return Parsed("image", picture=png)
    ext = _ext(name)
    if ext in DOCUMENTS:
        return _document(name, data)
    if data[:2] == b"\x1f\x8b" or data[:4] == b"PK\x03\x04" or tarfile_like(data):
        return _archive(name, data, tz)
    return _text(_decode(name, data))


def _decode(name: str, data: bytes) -> str:
    if not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        head = data[:65536]
        if head.count(0) > len(head) // 1000:
            raise Unreadable(f"{name} is a binary file The Watcher can't read. It reads text, packet captures (.pcap, "
                             ".pcapng), pictures, PDF and Office files, and .zip/.gz/.tar of those.")
    return decode_text(data)


def _clean(text: str) -> str:
    return text.replace("\x00", "")  # Postgres text can't hold it


def _text(raw: str, warning: str = "") -> Parsed:
    raw = _clean(raw.replace("\r\n", "\n").replace("\r", "\n"))
    if len(raw) > MAX_TEXT:
        raw = raw[:MAX_TEXT]
        warning = warning or f"Only the first {MAX_TEXT // 1_000_000} million characters were kept."
    text = redact(raw, data=True)
    return Parsed("text", text, text_overview(text), warning, text.count(R) - raw.count(R))


def _document(name: str, data: bytes) -> Parsed:
    from app.ingestion import parsers

    try:
        doc = parsers.parse(name, data)
    except Exception as exc:
        raise Unreadable(f"{name} could not be read: {str(exc)[:200]}") from exc
    parts = []
    for s in doc.sections:
        where = ", ".join(f"{k} {s.meta[k]}" for k in ("page", "slide", "sheet") if s.meta.get(k))
        parts.append((f"--- {where}\n" if where else "") + s.text)
    p = _text("\n".join(parts))
    p.kind = "document"
    return p


# ----------------------------------------------------------------- archives --- #
def tarfile_like(data: bytes) -> bool:
    return data[257:262] == b"ustar"


def _gunzip(data: bytes) -> tuple[bytes, bool]:
    """(content, cut): a half-uploaded .gz still gives what it holds."""
    out, left = [], MAX_UNPACKED
    try:
        while data and left > 0:  # a .gz may be several joined together
            d = zlib.decompressobj(31)
            out.append(d.decompress(data, left))
            left -= len(out[-1])
            if not d.eof:
                return b"".join(out), True
            data = d.unused_data.lstrip(b"\x00")
            if data[:2] != b"\x1f\x8b":
                break
    except zlib.error:
        return b"".join(out), True
    return b"".join(out), left <= 0


def _members(data: bytes):
    """(name, reader) of the files inside a zip or tar."""
    if data[:4] == b"PK\x03\x04":
        z = zipfile.ZipFile(io.BytesIO(data))
        for i in z.infolist():
            if not i.is_dir():
                yield i.filename, lambda n, i=i: z.open(i).read(n)
    else:
        t = tarfile.open(fileobj=io.BytesIO(data))
        for m in t:
            if m.isfile():
                yield m.name, lambda n, m=m: t.extractfile(m).read(n)


def _archive(name: str, data: bytes, tz: str) -> Parsed:
    cut = False
    if data[:2] == b"\x1f\x8b":
        data, cut = _gunzip(data)
        if not data:
            raise Unreadable(f"{name} is damaged: nothing could be unpacked")
        if not (tarfile_like(data) or data[:4] == b"PK\x03\x04"):
            inner = re.sub(r"\.gz$", "", name, flags=re.I)
            p = parse(inner, data, tz) if data[:2] != b"\x1f\x8b" else None
            if p is None:
                raise Unreadable(f"{name} is compressed twice; unpack it once and attach the result")
            if cut:
                p.warning = "The .gz file is cut short or very large: only the part that unpacked was read."
            return p
    parts, skipped, used = [], [], 0
    try:
        for n, (member, read) in enumerate(_members(data)):
            left = min(MAX_UNPACKED - used, MAX_TEXT - sum(map(len, parts)))
            if n >= MAX_MEMBERS or left <= 0:
                cut = True
                break
            raw = read(left + 1)
            used += len(raw)
            if len(raw) > left:
                raw, cut = raw[:left], True
            if raw[:2] == b"\x1f\x8b":
                raw, member_cut = _gunzip(raw)
                used += len(raw)
                cut = cut or member_cut
            try:
                if pcap.is_capture(raw):
                    text = pcap.analyse(raw, tz)[1]
                elif raw and _picture(raw) is None and _ext(member) not in DOCUMENTS:
                    text = _decode(member, raw)
                else:
                    skipped.append(member)
                    continue
            except ValueError:
                skipped.append(member)
                continue
            parts.append(f"==> {member} <==\n{text.rstrip()}\n")
    except (zipfile.BadZipFile, tarfile.TarError, zlib.error, RuntimeError, EOFError, OSError) as exc:
        if not parts:
            why = "it is password-protected" if "password" in str(exc) else "it is damaged"
            raise Unreadable(f"{name} could not be unpacked: {why}") from exc
        cut = True
    if not parts:
        raise Unreadable(f"{name} holds no text or captures. Attach pictures and documents one by one.")
    notes = []
    if cut:
        notes.append("Not everything in the archive was read (too large, or damaged).")
    if skipped:
        notes.append(f"Skipped {len(skipped)} file(s) that are not text: {', '.join(skipped[:5])}"
                     + (" and more" if len(skipped) > 5 else "") + ".")
    return _text("\n".join(parts), " ".join(notes))


# ------------------------------------------------------------------- pictures --- #
def _picture(data: bytes) -> bytes | None:
    """A PNG of a bounded size, or None when this is not a picture. Re-encoding drops metadata (GPS, author)."""
    if not (data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff" or data[:4] == b"GIF8"
            or data[:2] == b"BM" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        return None
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "GIF", "BMP", "WEBP")) as im:
            if im.width * im.height > MAX_PIXELS:
                raise Unreadable(f"the picture is too large ({im.width}x{im.height})")
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((PICTURE_SIDE, PICTURE_SIDE))
            out = io.BytesIO()
            im.save(out, "PNG", optimize=True)
            return out.getvalue()
    except Unreadable:
        raise
    except Exception as exc:
        if data[:2] == b"BM":
            return None  # a text file may start with "BM"
        raise Unreadable("the picture is damaged") from exc


# ----------------------------------------------------------------- overview --- #
# `show version`   |   ------ show version ------   |   leaf-101# show version
_COMMAND = re.compile(r"^(?:`(?P<a>(?:show|sh|moquery|cat|vsh|acidiag|fabric|get|diagnose|display) [^`]{2,120})`"
                      r"|[-=*#\s]{3,}(?P<b>(?:show|get|diagnose|display) [\w ./:|\"-]{2,100}?)[-=*#\s]{3,}"
                      r"|[\w.:()@/~-]{1,60}[#>$]\s?(?P<c>(?:show|sh|moquery|cat|vsh|acidiag|fabric|get|diagnose|display)"
                      r" .{2,120})|==> (?P<d>.{1,200}) <==)\s*$")
_LEVEL = re.compile(r"%[A-Z][\w-]*-(?P<cisco>[0-7])-[A-Z]\w*|\b(?P<word>emerg(?:ency)?|alert|crit(?:ical)?|fatal|panic|"
                    r"err(?:or)?|warn(?:ing)?)\b", re.I)
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?|\d{4} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +"
                   r"\d{1,2} \d\d:\d\d:\d\d|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +\d{1,2} "
                   r"(?:\d{4} )?\d\d:\d\d:\d\d|\d\d/\d\d/\d{4}[ ,]+\d\d:\d\d:\d\d")
_ZERO = re.compile(r"\b0 (?:[\w-]+ )?$")
_VARIES = re.compile(r"0x[0-9a-f]+|\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b|\d+", re.I)


def sections(text: str) -> list[tuple[int, str]]:
    """(line number, command or file name) for each show command or archive member in the text."""
    out = []
    for i, line in enumerate(text.split("\n"), 1):
        if len(line) < 240 and (m := _COMMAND.match(line)):
            out.append((i, " ".join(next(g for g in m.groups() if g).split())))
    return out


def _level(line: str) -> str:
    m = _LEVEL.search(line)
    if not m:
        return ""
    if m["cisco"]:
        return "error" if m["cisco"] <= "3" else "warning" if m["cisco"] == "4" else ""
    if _ZERO.search(line[:m.start()]):
        return ""  # a counter that says "0 input error" is good news
    return "warning" if m["word"].lower().startswith("warn") else "error"


def text_overview(text: str) -> str:
    lines = text.split("\n")
    out = [f"{len(lines):,} lines, {len(text):,} characters"]
    cmds = sections(text)
    if cmds:
        names = [f"{c} (line {i:,})" for i, c in cmds]
        out.append(f"{len(cmds):,} commands or files inside: " + ", ".join(names[:40])
                   + (f" (+{len(names) - 40} more)" if len(names) > 40 else ""))
    # a time at the start of a line is a log's; one deep inside a line may be anything
    stamps = [m[0] for line in lines if (m := _TIME.search(line[:60]))]
    if len(stamps) > 1:
        out.append(f"{len(stamps):,} lines with a time, first {stamps[0]}, last {stamps[-1]}")
    levels: Counter = Counter()
    seen: Counter = Counter()
    first: dict[str, tuple[int, str]] = {}
    for i, line in enumerate(lines, 1):
        lv = _level(line[:600])
        if not lv:
            continue
        levels[lv] += 1
        if lv == "error":
            sig = _VARIES.sub("#", _TIME.sub("", line[:300])).strip()
            seen[sig] += 1
            first.setdefault(sig, (i, line.strip()[:220]))
    if levels:
        out.append(f"{levels['error']:,} lines read like errors, {levels['warning']:,} like warnings")
        out += [f"- {c:,}x, first on line {first[s][0]:,}: {first[s][1]}" for s, c in seen.most_common(6)]
    if not cmds and not levels:
        start = [x.strip()[:160] for x in lines if x.strip()][:4]
        out.append("Starts with: " + " / ".join(start))
    return "\n".join(out)


# --------------------------------------------------------------- isolation --- #
async def parse_async(name: str, data: bytes, tz: str) -> Parsed:
    """Parse without blocking the event loop. A big file goes to its own process: parsing is pure Python and would
    otherwise slow every other person's page, and a runaway one can be stopped."""
    if len(data) < ISOLATE_OVER and data[:2] != b"\x1f\x8b" and data[:4] != b"PK\x03\x04":
        return await asyncio.to_thread(parse, name, data, tz)
    pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
    try:
        fut = asyncio.get_running_loop().run_in_executor(pool, parse, name, data, tz)
        return await asyncio.wait_for(fut, TIMEOUT_S)
    except TimeoutError:
        for p in list((pool._processes or {}).values()):
            p.terminate()  # shutdown alone would let it run on
        raise Unreadable(f"{name} took longer than {TIMEOUT_S // 60} minutes to read; attach a smaller part") from None
    except ValueError:  # Unreadable, or a capture with no packets
        raise
    except Exception as exc:  # the process died: out of memory, or a parser crash
        log.warning("attachment parser failed: %r", exc)
        raise Unreadable(f"{name} could not be read (the parser stopped). Attach a smaller part.") from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


async def parse_text_async(text: str) -> Parsed:
    return await asyncio.to_thread(_text, text)
