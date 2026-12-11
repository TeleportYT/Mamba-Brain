"""A tiny PDF writer (no dependencies) for the self-check and tests: a heading, a paragraph and a ruled
table, so a parser can be checked for text, headings and table structure on any machine, offline."""

from __future__ import annotations

SAMPLE_ROWS = [["Device", "Role", "Mgmt IP"],
               ["dc1-leaf-101", "leaf", "10.10.1.101"],
               ["dc1-leaf-102", "leaf", "10.10.1.102"],
               ["dc1-spine-201", "spine", "10.10.1.201"]]


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def sample_pdf(title: str = "DC1 Fabric Runbook", rows: list[list[str]] | None = None) -> bytes:
    rows = rows or SAMPLE_ROWS
    ops: list[str] = []

    def text(x: float, y: float, size: int, s: str, font: str = "F1") -> None:
        ops.append(f"BT /{font} {size} Tf {x} {y} Td ({_esc(s)}) Tj ET")

    text(72, 760, 20, title, "F2")
    text(72, 728, 14, "1. Management addresses", "F2")
    text(72, 706, 11, "Every fabric node is reachable on its out-of-band management address below.")
    text(72, 690, 11, "Changes to these addresses need a change request and a rollback plan.")
    x0, y0, cw, rh = 72, 660, 150, 24
    n, m = len(rows), len(rows[0])
    ops.append("0.6 w")
    for i in range(n + 1):
        ops.append(f"{x0} {y0 - i * rh} m {x0 + m * cw} {y0 - i * rh} l S")
    for j in range(m + 1):
        ops.append(f"{x0 + j * cw} {y0} m {x0 + j * cw} {y0 - n * rh} l S")
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            text(x0 + j * cw + 6, y0 - i * rh - 16, 11, cell, "F2" if i == 0 else "F1")
    text(72, y0 - n * rh - 36, 14, "2. Escalation", "F2")
    text(72, y0 - n * rh - 58, 11, "If a spine is down, open a P1 and call the on-call network engineer.")
    stream = "\n".join(ops).encode("latin-1")

    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Title (" + _esc(title).encode("latin-1") + b") >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\n" % (len(objs) + 1, len(objs))
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)
