"""Builds sample .docx files exercising the converter (used by tests and for manual checks)."""
from __future__ import annotations

import io
import sys

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image


def _png(color=(200, 30, 30), size=(400, 200)) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    buf.seek(0)
    return buf


def _add_field(paragraph, instr: str, cached: str) -> None:
    def fld(kind):
        r = paragraph.add_run()
        el = OxmlElement("w:fldChar")
        el.set(qn("w:fldCharType"), kind)
        r._r.append(el)

    fld("begin")
    r = paragraph.add_run()
    it = OxmlElement("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = f" {instr} "
    r._r.append(it)
    fld("separate")
    paragraph.add_run(cached)
    fld("end")


def build_dilekce() -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.5)
    sec.top_margin = sec.bottom_margin = Cm(2)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)

    sec.header.paragraphs[0].text = "Av. Örnek Hukuk Bürosu"
    fp = sec.footer.paragraphs[0]
    fp.add_run("Sayfa ")
    _add_field(fp, "PAGE", "1")

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("İSTANBUL ANADOLU 3. ASLİYE HUKUK MAHKEMESİ'NE")
    r.bold = True

    p = doc.add_paragraph()
    p.paragraph_format.tab_stops.add_tab_stop(Cm(4))
    p.add_run("DOSYA NO\t: 2026/123 Esas")

    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(4)
    p.paragraph_format.first_line_indent = Cm(-4)
    p.paragraph_format.tab_stops.add_tab_stop(Cm(4))
    p.add_run("DAVACI\t: Ayşe ÇELİK, uzun bir adres satırı ki ikinci satıra taşsın diye uzatılmış bir metin.")

    p = doc.add_paragraph("Açıklamalar:", style="Heading 1")
    for text in ("Birinci madde ğüşıöç", "İkinci madde", "Üçüncü madde"):
        doc.add_paragraph(text, style="List Number")
    for text in ("Madde imi bir", "Madde imi iki"):
        doc.add_paragraph(text, style="List Bullet")

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.first_line_indent = Cm(1.25)
    p.paragraph_format.line_spacing = 1.5
    p.paragraph_format.space_after = Pt(6)
    r = p.add_run("İki yana yaslı, 1,5 satır aralıklı paragraf. ")
    r = p.add_run("Kalın")
    r.bold = True
    p.add_run(", ")
    r = p.add_run("italik")
    r.italic = True
    p.add_run(", ")
    r = p.add_run("altı çizili")
    r.underline = True
    p.add_run(" ve ")
    r = p.add_run("kırmızı")
    r.font.color.rgb = RGBColor(0xC0, 0, 0)
    p.add_run(" metin. Satır sonu:")
    p.add_run().add_break(WD_BREAK.LINE)
    p.add_run("yeni satır. H")
    r = p.add_run("2")
    r.font.subscript = True
    p.add_run("O ve x")
    r = p.add_run("2")
    r.font.superscript = True

    p = doc.add_paragraph()
    p.paragraph_format.tab_stops.add_tab_stop(Cm(16), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
    p.add_run("İçindekiler girdisi\t5")

    table = doc.add_table(rows=3, cols=3)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, row in enumerate(table.rows):
        for j, cell in enumerate(row.cells):
            cell.text = f"H{i}{j}"
    a = table.cell(0, 0).merge(table.cell(0, 1))
    a.text = "Birleşik başlık"

    doc.add_paragraph().add_run().add_picture(_png(), width=Cm(6))

    p = doc.add_paragraph("Sayfa sonundan önce")
    p.add_run().add_break(WD_BREAK.PAGE)
    p.add_run("Sayfa sonundan sonra")

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.add_run("Davacı Vekili\nAv. Mehmet YILMAZ")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_landscape() -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Cm(29.7), Cm(21)
    doc.add_paragraph("Yatay sayfa")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "sample.docx"
    with open(out, "wb") as fh:
        fh.write(build_dilekce())
    print("wrote", out)
