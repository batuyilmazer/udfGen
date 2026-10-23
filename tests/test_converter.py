from __future__ import annotations

import io
import zipfile

import pytest
from lxml import etree

from app.converter import ConversionError, convert_word
from app.converter.model import Document, ImageRun, Paragraph, RunStyle, TextRun
from app.converter.numbering import format_number, to_roman
from app.converter.udf_writer import utf16_len, validate_udf, write_udf

from .docx_builder import build_docx, p
from .make_samples import build_dilekce, build_landscape


def parse(udf: bytes):
    with zipfile.ZipFile(io.BytesIO(udf)) as z:
        assert z.namelist() == ["content.xml"]
        root = etree.fromstring(z.read("content.xml"))
    assert root.get("format_id") == "1.8"
    return root, root.findtext("content")


def para_texts(root, text):
    out = []
    units = text.encode("utf-16-le")
    for para in root.iter("paragraph"):
        leaves = [c for c in para if c.get("startOffset") is not None]
        s = int(leaves[0].get("startOffset"))
        e = int(leaves[-1].get("startOffset")) + int(leaves[-1].get("length"))
        out.append(units[2 * s:2 * e].decode("utf-16-le").rstrip("\n"))
    return out


def convert(docx: bytes):
    res = convert_word(docx, "t.docx")
    assert validate_udf(res.data) is None
    root, text = parse(res.data)
    return root, text, res.warnings


# ----------------------------------------------------------------------------- writer
def test_writer_offsets_are_utf16_and_cdata_is_escaped():
    doc = Document(body=[Paragraph(inlines=[TextRun("emoji 😀 ]]> son", RunStyle())])])
    data = write_udf(doc)
    assert validate_udf(data) is None
    root, text = parse(data)
    assert text == "emoji 😀 ]]> son\n\n"
    content = root.find("elements/paragraph/content")
    assert int(content.get("length")) == utf16_len("emoji 😀 ]]> son") == 16


def test_writer_strips_xml_illegal_characters():
    doc = Document(body=[Paragraph(inlines=[TextRun("a\x01b\x0bc", RunStyle())])])
    root, text = parse(write_udf(doc))
    assert text.startswith("abc\n")


def test_empty_document_has_one_paragraph():
    data = write_udf(Document())
    assert validate_udf(data) is None
    root, text = parse(data)
    assert len(root.findall("elements/paragraph")) == 1


def test_image_is_written_with_size():
    doc = Document(body=[Paragraph(inlines=[ImageRun(data=b"\x89PNG....", width=120.5, height=60.0)])])
    root, _ = parse(write_udf(doc))
    img = root.find(".//image")
    assert img.get("width") == "120.5" and img.get("height") == "60.0" and img.get("length") == "1"


# ----------------------------------------------------------------------------- full samples
def test_sample_petition_round_trip():
    root, text, warnings = convert(build_dilekce())
    paras = para_texts(root, text)
    assert paras[0] == "Av. Örnek Hukuk Bürosu"  # header comes first in the text stream
    assert root.find("elements/header") is not None
    footer = root.find("elements/footer")
    assert footer is not None and footer.get("pageNumber-spec")  # PAGE field → UYAP page numbering
    assert "1.\tBirinci madde ğüşıöç" in paras
    assert "•\tMadde imi bir" in paras
    assert "DOSYA NO\t: 2026/123 Esas" in paras
    assert root.find(".//page-break/paragraph") is not None
    assert root.find(".//image") is not None
    # merged header row becomes its own 2-column table
    tables = root.findall("elements/table")
    assert [t.get("columnCount") for t in tables] == ["2", "3"]
    assert any("birleştirme" in w for w in warnings)

    title = root.findall("elements/paragraph")[0]
    assert title.get("Alignment") == "1"
    assert title.find("content").get("bold") == "true"

    justified = [pp for pp in root.iter("paragraph") if pp.get("Alignment") == "3"]
    assert justified and justified[0].get("FirstLineIndent") == "35.45" and justified[0].get("LineSpacing") == "0.5"

    page = root.find("properties/pageFormat")
    assert page.get("mediaSizeName") == "1" and page.get("paperOrientation") == "1"
    assert abs(float(page.get("leftMargin")) - 70.87) < 0.1


def test_landscape_margins_are_rotated():
    root, _, _ = convert(build_landscape())
    page = root.find("properties/pageFormat")
    assert page.get("paperOrientation") == "0"


def test_hanging_indent_and_tab_stops():
    body = p("DAVACI\t: Ad Soyad", ppr='<w:ind w:left="2268" w:hanging="2268"/><w:tabs><w:tab w:val="left" w:pos="2268"/></w:tabs>')
    root, text, _ = convert(build_docx(body))
    para = root.find("elements/paragraph")
    assert para.get("LeftIndent") == "0.0" and para.get("Hanging") == "113.4"
    assert para.get("TabSet").startswith("113.4:0:0,")
    assert root.find("elements/paragraph/tab") is not None


def test_right_tab_with_dot_leader():
    body = p("Bölüm\t5", ppr='<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9000"/></w:tabs>')
    root, _, _ = convert(build_docx(body))
    assert root.find("elements/paragraph").get("TabSet").startswith("450.0:1:1")


# ----------------------------------------------------------------------------- run formatting
STYLES = """<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:sz w:val="22"/><w:lang w:val="tr-TR"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Baslik"><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:b/><w:caps/><w:sz w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Liste"><w:basedOn w:val="Normal"/><w:pPr><w:contextualSpacing/></w:pPr></w:style>
<w:style w:type="character" w:styleId="Vurgu"><w:rPr><w:i/><w:color w:val="FF0000"/></w:rPr></w:style>
</w:styles>"""


def test_style_cascade_caps_and_character_styles():
    body = (p("istanbul ılgaz", ppr='<w:pStyle w:val="Baslik"/>')
            + '<w:p><w:r><w:t xml:space="preserve">düz </w:t></w:r><w:r><w:rPr><w:rStyle w:val="Vurgu"/><w:b/></w:rPr><w:t>vurgulu</w:t></w:r>'
              '<w:r><w:rPr><w:sz w:val="21"/><w:highlight w:val="yellow"/><w:strike/><w:u w:val="single"/></w:rPr><w:t>x</w:t></w:r></w:p>')
    root, text, _ = convert(build_docx(body, styles=STYLES))
    paras = para_texts(root, text)
    assert paras[0] == "İSTANBUL ILGAZ"  # Turkish-aware uppercasing
    title = root.findall("elements/paragraph")[0]
    assert title.get("Alignment") == "1"
    c = title.find("content")
    assert (c.get("family"), c.get("size"), c.get("bold")) == ("Arial", "14", "true")
    contents = root.findall("elements/paragraph")[1].findall("content")
    assert contents[0].get("size") == "11" and contents[0].get("italic") is None
    assert contents[1].get("italic") == "true" and contents[1].get("bold") == "true"
    assert contents[1].get("foreground") == str(0xFFFF0000 - (1 << 32))
    x = contents[2]
    assert x.get("size") == "11"  # 10.5pt rounds to an integer size
    assert x.get("background") == str(0xFFFFFF00 - (1 << 32))
    assert x.get("strikethrough") == "true" and x.get("underline") == "true"
    assert title.get("SpaceBelow") == "6.0" and title.get("LineSpacing") == "0.15"


def test_contextual_spacing_between_same_style_paragraphs():
    body = p("a", ppr='<w:pStyle w:val="Liste"/>') + p("b", ppr='<w:pStyle w:val="Liste"/>') + p("c")
    root, _, _ = convert(build_docx(body, styles=STYLES))
    a, b, c = root.findall("elements/paragraph")
    assert a.get("SpaceBelow") == "0.0"
    assert b.get("SpaceBelow") == "6.0"  # next paragraph has another style


def test_hidden_deleted_and_inserted_text():
    body = ('<w:p><w:r><w:t xml:space="preserve">görünür </w:t></w:r><w:r><w:rPr><w:vanish/></w:rPr><w:t>gizli</w:t></w:r>'
            '<w:del w:id="1" w:author="a"><w:r><w:delText>silinen</w:delText></w:r></w:del>'
            '<w:ins w:id="2" w:author="a"><w:r><w:t>eklenen</w:t></w:r></w:ins></w:p>')
    root, text, _ = convert(build_docx(body))
    assert para_texts(root, text) == ["görünür eklenen"]


def test_fields_show_cached_result_only():
    body = ('<w:p><w:r><w:t xml:space="preserve">Tarih: </w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> DATE \\@ "dd.MM.yyyy" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>16.10.2026</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
            '<w:fldSimple w:instr=" MERGEFIELD Ad "><w:r><w:t xml:space="preserve"> «Ad»</w:t></w:r></w:fldSimple></w:p>')
    root, text, _ = convert(build_docx(body))
    assert para_texts(root, text) == ["Tarih: 16.10.2026 «Ad»"]


def test_symbol_characters_are_mapped():
    body = '<w:p><w:r><w:sym w:font="Wingdings" w:char="F0FC"/><w:t xml:space="preserve"> tamam</w:t></w:r></w:p>'
    root, text, _ = convert(build_docx(body))
    assert para_texts(root, text) == ["✓ tamam"]


# ----------------------------------------------------------------------------- numbering
NUMBERING = """<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:abstractNum w:abstractNumId="0">
 <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>
 <w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2."/><w:pPr><w:ind w:left="1440" w:hanging="720"/></w:pPr></w:lvl>
 <w:lvl w:ilvl="2"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%3)"/><w:suff w:val="space"/></w:lvl>
</w:abstractNum>
<w:abstractNum w:abstractNumId="1">
 <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="upperRoman"/><w:lvlText w:val="%1-"/></w:lvl>
</w:abstractNum>
<w:abstractNum w:abstractNumId="2">
 <w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText w:val=""/><w:rPr><w:rFonts w:ascii="Symbol" w:hAnsi="Symbol"/></w:rPr></w:lvl>
</w:abstractNum>
<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>
<w:num w:numId="3"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>
<w:num w:numId="4"><w:abstractNumId w:val="2"/></w:num>
</w:numbering>"""


def num(n, lvl=0):
    return f'<w:numPr><w:ilvl w:val="{lvl}"/><w:numId w:val="{n}"/></w:numPr>'


def test_multilevel_numbering_labels():
    body = "".join([
        p("Bir", num(1)), p("Bir.bir", num(1, 1)), p("harf", num(1, 2)), p("harf2", num(1, 2)),
        p("Bir.iki", num(1, 1)), p("İki", num(1)), p("İki.bir", num(1, 1)),
        p("Roma", num(2)), p("Roma", num(2)), p("Yeniden", num(3)), p("Madde", num(4)),
    ])
    root, text, _ = convert(build_docx(body, numbering=NUMBERING))
    assert para_texts(root, text) == [
        "1.\tBir", "1.1.\tBir.bir", "a) harf", "b) harf2", "1.2.\tBir.iki", "2.\tİki", "2.1.\tİki.bir",
        "I-\tRoma", "II-\tRoma", "I-\tYeniden", "•\tMadde",
    ]
    first = root.findall("elements/paragraph")[0]
    assert first.get("LeftIndent") == "18.0" and first.get("Hanging") == "18.0"
    assert first.get("TabSet").startswith("18.0:0:0")


def test_number_formats():
    assert to_roman(1994) == "MCMXCIV"
    assert format_number(28, "lowerLetter") == "bb"
    assert format_number(3, "decimalZero") == "03"


# ----------------------------------------------------------------------------- tables
def tc(text, tcpr=""):
    return f"<w:tc>{f'<w:tcPr>{tcpr}</w:tcPr>' if tcpr else ''}{p(text)}</w:tc>"


def test_table_merges_borders_and_nested_tables():
    nested = f'<w:tbl><w:tblGrid><w:gridCol w:w="1000"/></w:tblGrid><w:tr>{tc("iç")}</w:tr></w:tbl>'
    span2 = '<w:gridSpan w:val="2"/>'
    restart = '<w:vMerge w:val="restart"/>'
    shade = '<w:shd w:val="clear" w:fill="D9D9D9"/>'
    body = (
        '<w:tbl><w:tblPr><w:tblBorders><w:top w:val="single"/><w:insideH w:val="single"/></w:tblBorders></w:tblPr>'
        '<w:tblGrid><w:gridCol w:w="2000"/><w:gridCol w:w="3000"/><w:gridCol w:w="4000"/></w:tblGrid>'
        f'<w:tr>{tc("A", span2)}{tc("B", restart)}</w:tr>'
        f'<w:tr>{tc("C")}{tc("D")}{tc("", "<w:vMerge/>")}</w:tr>'
        f'<w:tr>{tc("E")}<w:tc>{nested}{p("")}</w:tc>{tc("F", shade)}</w:tr>'
        '</w:tbl>' + p("sonra")
    )
    root, text, warnings = convert(build_docx(body))
    tables = root.findall("elements/table")
    assert len(tables) == 2
    assert tables[0].get("columnSpans") == "250,200" and tables[0].get("border") == "borderCell"
    assert tables[1].get("columnSpans") == "100,150,200" and len(tables[1].findall("row")) == 2
    cells = tables[1].findall("row")[1].findall("cell")
    assert cells[2].get("background") == str(0xFFD9D9D9 - (1 << 32))
    texts = para_texts(root, text)
    assert "iç" in texts and texts[-1] == "sonra"
    assert any("İç içe" in w for w in warnings)


# ----------------------------------------------------------------------------- notes, breaks
FOOTNOTES = """<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>
<w:footnote w:id="1"><w:p><w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteRef/></w:r><w:r><w:t xml:space="preserve"> Yargıtay kararı.</w:t></w:r></w:p></w:footnote>
</w:footnotes>"""


def test_footnotes_are_appended():
    body = '<w:p><w:r><w:t>Metin</w:t></w:r><w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteReference w:id="1"/></w:r></w:p>'
    root, text, _ = convert(build_docx(body, footnotes=FOOTNOTES))
    paras = para_texts(root, text)
    assert paras[0] == "Metin1"
    assert paras[-1] == "1 Yargıtay kararı."
    sup = root.findall("elements/paragraph")[0].findall("content")[1]
    assert sup.get("superscript") == "true"


def test_line_and_page_breaks_split_paragraphs():
    body = ('<w:p><w:pPr><w:spacing w:before="240" w:after="240"/><w:ind w:firstLine="709"/></w:pPr>'
            '<w:r><w:t>bir</w:t><w:br/><w:t>iki</w:t><w:br w:type="page"/><w:t>üç</w:t></w:r></w:p>')
    root, text, _ = convert(build_docx(body))
    blocks = list(root.find("elements"))
    assert [b.tag for b in blocks] == ["paragraph", "paragraph", "page-break", "paragraph"]
    assert para_texts(root, text) == ["bir", "iki", "", "üç"]
    assert blocks[0].get("SpaceAbove") == "12.0" and blocks[0].get("SpaceBelow") == "0.0"
    assert blocks[0].get("FirstLineIndent") == "35.45" and blocks[1].get("FirstLineIndent") == "0.0"
    assert blocks[3].get("SpaceBelow") == "12.0"


# ----------------------------------------------------------------------------- errors
def test_rejects_non_word_files():
    with pytest.raises(ConversionError):
        convert_word(b"not a zip", "a.docx")
    with pytest.raises(ConversionError):
        convert_word(b"%PDF-1.4", "a.pdf")


def test_rejects_encrypted_or_legacy_without_libreoffice(monkeypatch):
    monkeypatch.setattr("app.converter.soffice_path", lambda: None)
    with pytest.raises(ConversionError):
        convert_word(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, "a.doc")
    with pytest.raises(ConversionError):
        convert_word(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, "a.docx")


def test_zip_bomb_guard():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * (130 * 1024 * 1024))
    with pytest.raises(ConversionError):
        convert_word(buf.getvalue(), "a.docx")


def _rewrite(docx: bytes, name: str, transform) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(docx))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            dst.writestr(item.filename, transform(data) if item.filename == name else data)
    return out.getvalue()


def test_xxe_entities_are_not_expanded(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("GIZLI-ICERIK")
    doctype = f'<!DOCTYPE d [<!ENTITY e SYSTEM "file://{secret}">]>'.encode()
    evil = _rewrite(build_docx(p("x &e; y")), "word/document.xml",
                    lambda d: d.replace(b"<w:document", doctype + b"<w:document", 1))
    try:
        res = convert_word(evil, "a.docx")
    except ConversionError:
        return
    assert b"GIZLI" not in zipfile.ZipFile(io.BytesIO(res.data)).read("content.xml")


def test_corrupt_member_is_a_user_error():
    good = build_docx(p("x" * 200))
    info = zipfile.ZipFile(io.BytesIO(good)).getinfo("word/document.xml")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    bad = bytearray(good)
    bad[start:start + 40] = b"\xff" * 40  # garble the member data (CRC check fails on read)
    with pytest.raises(ConversionError):
        convert_word(bytes(bad), "a.docx")
