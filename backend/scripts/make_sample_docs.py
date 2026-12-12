"""Generate demo documents for MAMBA_DEMO_MODE (run from backend/: python scripts/make_sample_docs.py)."""

import io
import zipfile
from pathlib import Path

import docx
from pptx import Presentation
from pptx.util import Inches, Pt

OUT = Path(__file__).resolve().parents[1] / "sample_docs"

# ---- Standards (docx)
d = docx.Document()
d.core_properties.title = "DC Network Standards v3.2"
d.add_heading("DC Network Standards v3.2", 0)
d.add_heading("1. ACI Bridge Domains", 1)
d.add_paragraph("All production bridge domains MUST have ARP flooding disabled, unknown unicast set to "
                "hardware-proxy, and 'Limit IP Learning to Subnet' enabled. Any BD with unicast routing "
                "enabled MUST have at least one subnet configured.")
d.add_heading("2. ACI Contracts", 1)
d.add_paragraph("Contracts must not reference the 'default' (permit-any) filter in tenant PROD. Every contract "
                "must have exactly one provider EPG and at least one consumer. Duplicate contracts carrying the "
                "same filters between the same EPGs are forbidden. Every contract change requires a documented "
                "rollback step and a maintenance window.")
d.add_heading("3. Avi Load Balancer", 1)
d.add_paragraph("Every production pool MUST have at least two enabled members in different racks. "
                "TLS certificates must be renewed no later than 45 days before expiry. Every virtual service "
                "must have a runbook in \\\\fileserver\\NetEng\\Runbooks.")
t = d.add_table(rows=1, cols=3)
t.rows[0].cells[0].text, t.rows[0].cells[1].text, t.rows[0].cells[2].text = "Object", "Owner", "Runbook"
for row in [("vs-shop-web", "Web team", "RB-SHOP-01"), ("vs-intranet", "IT apps", "RB-INTRA-02")]:
    cells = t.add_row().cells
    for i, v in enumerate(row):
        cells[i].text = v
d.save(OUT / "Standards" / "DC-Network-Standards-v3.2.docx")

# ---- HLD (pptx)
prs = Presentation()
s = prs.slides.add_slide(prs.slide_layouts[1])
s.shapes.title.text = "Shop Application - HLD"
s.placeholders[1].text = ("EPG_WEB consumes C_WEB_TO_APP provided by EPG_APP.\n"
                          "EPG_APP consumes C_APP_TO_DB provided by EPG_DB (policy enforced).\n"
                          "Avi VS vs-shop-web (10.50.0.10) -> pool-shop-web (2 members).")
s.notes_slide.notes_text_frame.text = "Return traffic from DB must traverse the same border leaf pair (no asymmetric routing)."
s2 = prs.slides.add_slide(prs.slide_layouts[5])
s2.shapes.title.text = "Payments - migration plan (draft)"
tb = s2.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(2)).text_frame
tb.text = "vs-payments will move to a 2-member pool after Q1 hardware refresh. TBD: rollback."
tb.paragraphs[0].font.size = Pt(18)
prs.save(OUT / "HLD" / "Shop-HLD.pptx")

# ---- Runbook (txt, English, UTF-8)
(OUT / "Runbooks" / "RB-SHOP-01_vs-shop-web.txt").write_text(
    "RB-SHOP-01  vs-shop-web\n\nSymptoms: VS down or health < 50.\n\n"
    "1. Check pool-shop-web member health in Avi.\n2. Check EPG_WEB endpoints in APIC (fvCEp).\n"
    "3. Escalate to Web team on-call.\n\nRollback: none required (read-only checks).\n", encoding="utf-8")

# ---- Hebrew notepad (Windows-1255)
(OUT / "Runbooks" / "הערות-צוות-Mamba.txt").write_bytes(
    ("הערות צוות Mamba (L3)\n\n"
     "שינויים בחוזים (contracts) ב-ACI דורשים חלון תחזוקה ותוכנית חזרה (rollback) מתועדת.\n\n"
     "border-leaf-201 ו-border-leaf-202 הם זוג; אסור לנתב תעבורה חוזרת דרך זוג אחר (ניתוב אסימטרי).\n\n"
     "תעודת payments.corp.local מנוהלת ע\"י צוות האבטחה.\n").encode("cp1255"))

# ---- Topology (vsdx, minimal Visio package with a connector graph)
V = "http://schemas.microsoft.com/office/visio/2012/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def shape(i, text):
    return f'<Shape ID="{i}" Type="Shape"><Text>{text}</Text></Shape>'


shapes = [(1, "spine-201"), (2, "spine-202"), (3, "leaf-101"), (4, "leaf-102"), (5, "border-leaf-201"),
          (6, "border-leaf-202")]
links = [(10, 3, 1, "eth1/49"), (11, 3, 2, "eth1/50"), (12, 4, 1, "eth1/49"), (13, 4, 2, "eth1/50"),
         (14, 5, 1, "eth1/53"), (15, 6, 2, "eth1/53")]
body = "".join(shape(i, t) for i, t in shapes) + "".join(shape(c, lbl) for c, _, _, lbl in links)
connects = "".join(
    f'<Connect FromSheet="{c}" FromCell="BeginX" ToSheet="{a}"/><Connect FromSheet="{c}" FromCell="EndX" ToSheet="{b}"/>'
    for c, a, b, _ in links)
page = f'<?xml version="1.0" encoding="utf-8"?><PageContents xmlns="{V}"><Shapes>{body}</Shapes><Connects>{connects}</Connects></PageContents>'
pages = (f'<?xml version="1.0" encoding="utf-8"?><Pages xmlns="{V}" xmlns:r="{R}">'
         f'<Page ID="0" NameU="Fabric Pod-1" Name="Fabric Pod-1"><Rel r:id="rId1"/></Page></Pages>')
rels = ('<?xml version="1.0" encoding="utf-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.microsoft.com/visio/2010/relationships/page" Target="page1.xml"/></Relationships>')
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
    z.writestr("visio/pages/pages.xml", pages)
    z.writestr("visio/pages/_rels/pages.xml.rels", rels)
    z.writestr("visio/pages/page1.xml", page)
(OUT / "HLD" / "Fabric-Topology-Pod1.vsdx").write_bytes(buf.getvalue())
print("sample docs written to", OUT)
