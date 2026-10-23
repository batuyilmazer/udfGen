"""Serialises the document model into a UYAP .udf package.

A .udf file is a ZIP archive holding ``content.xml``. The layout mirrors what the
UYAP Doküman Editörü itself writes (format 1.8):

* ``<content>`` holds the whole plain text in a CDATA section; every paragraph
  ends with ``\\n`` and the text carries one extra trailing ``\\n`` (Swing's
  implied end-of-document newline).
* ``<elements>`` is the Swing element tree. Leaves (``content``, ``tab``,
  ``image``) point into the text with ``startOffset``/``length`` measured in
  UTF-16 code units and must tile the text without gaps or overlaps.
* Attribute names are javax.swing StyleConstants keys; colours are signed
  ``java.awt.Color#getRGB`` integers and font sizes must be integers.
"""
from __future__ import annotations

import base64
import io
import zipfile
from typing import Iterable, List, Optional, Tuple
from xml.sax.saxutils import quoteattr

from .model import (
    Block,
    Cell,
    Document,
    ImageRun,
    PageBreak,
    Paragraph,
    RunStyle,
    Table,
    TextRun,
)

FORMAT_ID = "1.8"
RESOLVER = "hvl-default"

# Header/footer frame attributes exactly as written by the UYAP editor.
_FRAME_ATTRS = [("foreground", "-8355712"), ("background", "-1")]
_PAGE_NUMBER_ATTRS = [
    ("pageNumber-spec", "BSP32_2120"),
    ("pageNumber-color", "-16777216"),
    ("pageNumber-fontFace", "Arial"),
    ("pageNumber-fontSize", "11"),
    ("pageNumber-fontBold", "false"),
    ("pageNumber-fontItalic", "false"),
    ("pageNumber-foreStr", ""),
    ("pageNumber-seperator", "/"),
]


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _num(value: float) -> str:
    """Format like java.lang.Float#toString for ordinary values ("12.0", "35.4375")."""
    value = round(float(value), 4)
    if value == 0:
        return "0.0"
    return repr(value)


def _xml_safe(text: str) -> str:
    """Drop characters that are illegal in XML 1.0 (the editor's writer does the same)."""
    out = []
    for ch in text:
        cp = ord(ch)
        if cp in (0x9, 0xA) or 0x20 <= cp <= 0xD7FF or 0xE000 <= cp <= 0xFFFD or cp >= 0x10000:
            out.append(ch)
    return "".join(out)


def _cdata(text: str) -> str:
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _attrs(pairs: Iterable[Tuple[str, str]]) -> str:
    return "".join(f" {k}={quoteattr(v)}" for k, v in pairs)


def _style_attrs(style: RunStyle) -> List[Tuple[str, str]]:
    attrs = [("resolver", RESOLVER), ("family", style.family), ("size", str(int(style.size)))]
    if style.bold:
        attrs.append(("bold", "true"))
    if style.italic:
        attrs.append(("italic", "true"))
    if style.underline:
        attrs.append(("underline", "true"))
    if style.strike:
        attrs.append(("strikethrough", "true"))
    if style.superscript:
        attrs.append(("superscript", "true"))
    elif style.subscript:
        attrs.append(("subscript", "true"))
    if style.color is not None:
        attrs.append(("foreground", str(style.color)))
    if style.background is not None:
        attrs.append(("background", str(style.background)))
    return attrs


class _Builder:
    def __init__(self) -> None:
        self.text: List[str] = []
        self.offset = 0
        self.xml: List[str] = []
        self.table_count = 0

    # -- text stream -------------------------------------------------------
    def _take(self, text: str) -> Tuple[int, int]:
        start = self.offset
        length = utf16_len(text)
        self.text.append(text)
        self.offset += length
        return start, length

    def _leaf(self, name: str, text: str, attrs: List[Tuple[str, str]]) -> str:
        start, length = self._take(text)
        return f"<{name}{_attrs(attrs + [('startOffset', str(start)), ('length', str(length))])} />"

    # -- blocks ------------------------------------------------------------
    def paragraph(self, p: Paragraph) -> str:
        pairs = [
            ("Alignment", str(p.alignment)),
            ("LeftIndent", _num(p.left_indent)),
            ("RightIndent", _num(p.right_indent)),
            ("FirstLineIndent", _num(p.first_line_indent)),
            ("Hanging", _num(p.hanging)),
            ("SpaceAbove", _num(p.space_above)),
            ("SpaceBelow", _num(p.space_below)),
            ("LineSpacing", _num(p.line_spacing)),
        ]
        if p.tabs:
            pairs.append(
                ("TabSet", ",".join(f"{_num(t.position)}:{t.align}:{t.leader}" for t in p.tabs))
            )
        pairs.append(("resolver", RESOLVER))

        leaves: List[str] = []
        for inline in p.inlines:
            if isinstance(inline, ImageRun):
                attrs = _style_attrs(inline.style) + [
                    ("imageData", base64.b64encode(inline.data).decode("ascii")),
                    ("width", _num(inline.width)),
                    ("height", _num(inline.height)),
                ]
                leaves.append(self._leaf("image", " ", attrs))
                continue
            text = _xml_safe(inline.text).replace("\r", "").replace("\n", " ")
            if not text:
                continue
            for i, chunk in enumerate(text.split("\t")):
                if i:
                    leaves.append(self._leaf("tab", "\t", _style_attrs(inline.style)))
                if chunk:
                    leaves.append(self._leaf("content", chunk, _style_attrs(inline.style)))
        leaves.append(self._leaf("content", "\n", _style_attrs(p.mark_style)))
        return f"<paragraph{_attrs(pairs)}>{''.join(leaves)}</paragraph>"

    def table(self, t: Table) -> str:
        self.table_count += 1
        cols = max(1, len(t.column_widths))
        spans = [max(1, int(round(w))) for w in t.column_widths] or [100]
        head = _attrs(
            [
                ("tableName", f"Tablo{self.table_count}"),
                ("columnCount", str(cols)),
                ("columnSpans", ",".join(str(s) for s in spans)),
                ("border", t.border),
            ]
        )
        rows = []
        for r_index, row in enumerate(t.rows, start=1):
            cells = []
            for cell in row.cells:
                cells.append(self.cell(cell))
            rows.append(
                f"<row{_attrs([('rowName', f'row{r_index}'), ('rowType', 'dataRow')])}>{''.join(cells)}</row>"
            )
        return f"<table{head}>{''.join(rows)}</table>"

    def cell(self, c: Cell) -> str:
        attrs = []
        if c.background is not None:
            attrs.append(("background", str(c.background)))
        paragraphs = c.paragraphs or [Paragraph()]
        return f"<cell{_attrs(attrs)}>{''.join(self.paragraph(p) for p in paragraphs)}</cell>"

    def page_break(self, pb: PageBreak) -> str:
        inner = self.paragraph(Paragraph(mark_style=pb.style))
        return f"<page-break>{inner}</page-break>"

    def block(self, b: Block) -> str:
        if isinstance(b, Paragraph):
            return self.paragraph(b)
        if isinstance(b, Table):
            return self.table(b)
        if isinstance(b, PageBreak):
            return self.page_break(b)
        raise TypeError(f"unknown block {type(b)!r}")


def build_content_xml(doc: Document) -> str:
    b = _Builder()
    parts: List[str] = []

    if doc.header:
        inner = "".join(b.paragraph(p) for p in doc.header)
        attrs = _FRAME_ATTRS + [("startPage", str(doc.header_start_page))]
        parts.append(f"<header{_attrs(attrs)}>{inner}</header>")

    body = doc.body or [Paragraph(mark_style=doc.default_style)]
    for block in body:
        parts.append(b.block(block))

    if doc.footer or doc.footer_page_numbers:
        footer_paras = doc.footer or [Paragraph(mark_style=doc.default_style)]
        inner = "".join(b.paragraph(p) for p in footer_paras)
        attrs = list(_FRAME_ATTRS)
        if doc.footer_page_numbers:
            attrs += _PAGE_NUMBER_ATTRS
        parts.append(f"<footer{_attrs(attrs)}>{inner}</footer>")

    # Swing documents carry one implied newline after the last element.
    b._take("\n")

    page = doc.page
    # UYAP stores the margins of the *portrait* paper (java.awt.print.Paper);
    # a landscape PageFormat rotates them counter-clockwise.
    if page.landscape:
        paper_left, paper_right = page.top, page.bottom
        paper_top, paper_bottom = page.right, page.left
    else:
        paper_left, paper_right, paper_top, paper_bottom = page.left, page.right, page.top, page.bottom
    page_format = _attrs(
        [
            ("mediaSizeName", str(page.media)),
            ("leftMargin", _num(paper_left)),
            ("rightMargin", _num(paper_right)),
            ("topMargin", _num(paper_top)),
            ("bottomMargin", _num(paper_bottom)),
            ("paperOrientation", "0" if page.landscape else "1"),
            ("headerFOffset", _num(page.header_offset)),
            ("footerFOffset", _num(page.footer_offset)),
        ]
    )

    ds = doc.default_style
    styles = (
        '<styles><style name="default" description="Geçerli" family="Dialog" size="12" '
        'bold="false" italic="false" foreground="-13421773" '
        'FONT_ATTRIBUTE_KEY="javax.swing.plaf.FontUIResource[family=Dialog,name=Dialog,style=plain,size=12]" />'
        f"<style{_attrs([('name', RESOLVER), ('description', 'Gövde'), ('family', ds.family), ('size', str(int(ds.size))), ('Alignment', '0'), ('LeftIndent', '0.0'), ('RightIndent', '0.0'), ('LineSpacing', '0.0'), ('SpaceAbove', '0.0'), ('SpaceBelow', '0.0')])} />"
        "</styles>"
    )

    return (
        '<?xml version="1.0" encoding="UTF-8" ?> \n\n'
        f'<template format_id="{FORMAT_ID}" >\n'
        f"<content>{_cdata(''.join(b.text))}</content>"
        f"<properties><pageFormat{page_format} /></properties>\n"
        f"<elements resolver=\"{RESOLVER}\">\n"
        + "".join(parts)
        + "\n</elements>\n"
        + styles
        + "\n</template>\n"
    )


def write_udf(doc: Document) -> bytes:
    xml = build_content_xml(doc)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.xml", xml.encode("utf-8"))
    return buf.getvalue()


def validate_udf(data: bytes) -> Optional[str]:
    """Structural self-check of a produced .udf. Returns an error message or None."""
    from lxml import etree

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            raw = zf.read("content.xml")
    except Exception as exc:  # pragma: no cover - defensive
        return f"zip: {exc}"
    try:
        root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
    except etree.XMLSyntaxError as exc:
        return f"xml: {exc}"
    text = root.findtext("content") or ""
    units = text.encode("utf-16-le")
    total = len(units) // 2

    expected = 0
    for el in root.find("elements").iter():
        start = el.get("startOffset")
        if start is None:
            continue
        start, length = int(start), int(el.get("length"))
        if start != expected or length <= 0:
            return f"offset gap/overlap at {expected} (element {el.tag} @ {start}+{length})"
        size = el.get("size")
        if size is not None and not size.lstrip("-").isdigit():
            return f"non-integer font size {size!r}"
        expected = start + length
    if expected != total - 1:
        return f"elements cover {expected} units, text has {total}"

    def unit_at(i: int) -> str:
        return units[2 * i : 2 * i + 2].decode("utf-16-le", errors="replace")

    for p in root.iter("paragraph"):
        leaves = [c for c in p if c.get("startOffset") is not None]
        if not leaves:
            return "empty paragraph element"
        last = leaves[-1]
        end = int(last.get("startOffset")) + int(last.get("length"))
        if unit_at(end - 1) != "\n":
            return f"paragraph ending at {end} does not end with a newline"
    return None
