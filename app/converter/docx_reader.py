"""Reads a WordprocessingML (.docx) package into the format-agnostic model.

The reader resolves Word's full formatting cascade so that every run and
paragraph carries explicit, final values:

    docDefaults → table style (incl. conditional formats) → paragraph style chain
    → numbering level → direct paragraph formatting
    and for runs additionally → character style chain → direct run formatting.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from lxml import etree

from . import images
from .model import (
    ALIGN_CENTER,
    ALIGN_JUSTIFIED,
    ALIGN_LEFT,
    ALIGN_RIGHT,
    BORDER_CELL,
    BORDER_NONE,
    BORDER_TABLE,
    MEDIA_A4,
    MEDIA_A5,
    MEDIA_EXECUTIVE,
    MEDIA_JIS_B5,
    MEDIA_LEGAL,
    MEDIA_LETTER,
    TAB_ALIGN_CENTER,
    TAB_ALIGN_DECIMAL,
    TAB_ALIGN_LEFT,
    TAB_ALIGN_RIGHT,
    TAB_LEAD_DOTS,
    TAB_LEAD_HYPHENS,
    TAB_LEAD_NONE,
    TAB_LEAD_THICKLINE,
    TAB_LEAD_UNDERLINE,
    Block,
    Cell,
    Document,
    ImageRun,
    PageBreak,
    PageSetup,
    Paragraph,
    Row,
    RunStyle,
    Table,
    TabStop,
    TextRun,
)
from .numbering import Numbering, map_symbol_char
from .ooxml import NS, R, WVAL, Package, q, w

DEFAULT_FONT = "Times New Roman"
DEFAULT_HALF_POINTS = 20  # Word's built-in default when styles.xml says nothing (10pt)
AUTO_SPACING = 14.0  # Word's "auto" paragraph spacing in points
NATURAL_LINE_FACTOR = 1.15  # typical (ascent+descent+leading)/size for Latin fonts

HIGHLIGHT_COLORS = {
    "yellow": "FFFF00", "green": "00FF00", "cyan": "00FFFF", "magenta": "FF00FF", "blue": "0000FF",
    "red": "FF0000", "darkBlue": "000080", "darkCyan": "008080", "darkGreen": "008000",
    "darkMagenta": "800080", "darkRed": "800000", "darkYellow": "808000", "darkGray": "808080",
    "lightGray": "C0C0C0", "black": "000000", "white": "FFFFFF",
}

JC_MAP = {
    "left": ALIGN_LEFT, "start": ALIGN_LEFT, "center": ALIGN_CENTER, "right": ALIGN_RIGHT, "end": ALIGN_RIGHT,
    "both": ALIGN_JUSTIFIED, "distribute": ALIGN_JUSTIFIED, "mediumKashida": ALIGN_JUSTIFIED,
    "highKashida": ALIGN_JUSTIFIED, "lowKashida": ALIGN_JUSTIFIED, "thaiDistribute": ALIGN_JUSTIFIED,
}

TAB_ALIGN_MAP = {
    "left": TAB_ALIGN_LEFT, "start": TAB_ALIGN_LEFT, "num": TAB_ALIGN_LEFT, "right": TAB_ALIGN_RIGHT,
    "end": TAB_ALIGN_RIGHT, "center": TAB_ALIGN_CENTER, "decimal": TAB_ALIGN_DECIMAL,
}
TAB_LEADER_MAP = {
    "none": TAB_LEAD_NONE, "dot": TAB_LEAD_DOTS, "middleDot": TAB_LEAD_DOTS, "hyphen": TAB_LEAD_HYPHENS,
    "underscore": TAB_LEAD_UNDERLINE, "heavy": TAB_LEAD_THICKLINE,
}

# Paper sizes in twips (portrait) → UYAP media index.
PAPER_TWIPS = [
    ((11906, 16838), MEDIA_A4),
    ((12240, 15840), MEDIA_LETTER),
    ((12240, 20160), MEDIA_LEGAL),
    ((8391, 11906), MEDIA_A5),
    ((10319, 14571), MEDIA_JIS_B5),
    ((10440, 15120), MEDIA_EXECUTIVE),
]

OFF = ("0", "false", "off", "none")


# --------------------------------------------------------------------------- helpers
def _measure(value: Optional[str]) -> Optional[float]:
    """Parse an OOXML measure (twips by default; also accepts pt/in/cm/mm suffixes) → twips."""
    if value is None:
        return None
    v = value.strip()
    try:
        if v.endswith("pt"):
            return float(v[:-2]) * 20
        if v.endswith("in"):
            return float(v[:-2]) * 1440
        if v.endswith("cm"):
            return float(v[:-2]) * 1440 / 2.54
        if v.endswith("mm"):
            return float(v[:-2]) * 1440 / 25.4
        return float(v)
    except ValueError:
        return None


def _pt(twips: Optional[float]) -> float:
    return (twips or 0.0) / 20.0


def _toggle(el: Optional[etree._Element]) -> Optional[bool]:
    if el is None:
        return None
    return (el.get(WVAL) or "true").lower() not in OFF


def _argb(hex_color: Optional[str]) -> Optional[int]:
    if not hex_color or hex_color.lower() in ("auto", "nil", "none"):
        return None
    try:
        rgb = int(hex_color[-6:], 16)
    except ValueError:
        return None
    value = 0xFF000000 | rgb
    return value - (1 << 32)  # signed 32-bit, like java.awt.Color#getRGB


def _css_length_pt(style: str, prop: str) -> Optional[float]:
    m = re.search(rf"(?:^|;)\s*{prop}\s*:\s*([0-9.]+)\s*(pt|in|cm|mm|px)?", style or "", re.I)
    if not m:
        return None
    value, unit = float(m.group(1)), (m.group(2) or "px").lower()
    return {"pt": value, "in": value * 72, "cm": value * 72 / 2.54, "mm": value * 72 / 25.4, "px": value * 0.75}[unit]


def tr_upper(text: str) -> str:
    return text.replace("i", "İ").replace("ı", "I").upper()


# --------------------------------------------------------------------------- property parsing
def parse_rpr(el: Optional[etree._Element], theme: Dict[str, str]) -> dict:
    d: dict = {}
    if el is None:
        return d
    rs = el.find(w("rStyle"))
    if rs is not None:
        d["rStyle"] = rs.get(WVAL)
    fonts = el.find(w("rFonts"))
    if fonts is not None:
        font = None
        theme_attr = fonts.get(w("asciiTheme")) or fonts.get(w("hAnsiTheme"))
        if theme_attr:
            font = theme.get("major" if theme_attr.startswith("major") else "minor")
        font = font or fonts.get(w("ascii")) or fonts.get(w("hAnsi")) or fonts.get(w("cs"))
        if font:
            d["font"] = font
    for tag, key in (("b", "bold"), ("i", "italic"), ("strike", "strike"), ("dstrike", "strike"),
                     ("caps", "caps"), ("smallCaps", "smallcaps"), ("vanish", "vanish")):
        t = _toggle(el.find(w(tag)))
        if t is not None:
            if key == "strike" and not t and d.get("strike"):
                continue
            d[key] = t
    sz = el.find(w("sz"))
    if sz is not None:
        try:
            d["size"] = float(sz.get(WVAL))
        except (TypeError, ValueError):
            pass
    u = el.find(w("u"))
    if u is not None:
        d["underline"] = (u.get(WVAL) or "single") not in ("none",)
    color = el.find(w("color"))
    if color is not None and color.get(WVAL):
        d["color"] = color.get(WVAL)
    hl = el.find(w("highlight"))
    if hl is not None:
        d["highlight"] = HIGHLIGHT_COLORS.get(hl.get(WVAL) or "")
    shd = el.find(w("shd"))
    if shd is not None:
        fill = shd.get(w("fill"))
        d["shd"] = None if (not fill or fill.lower() == "auto" or shd.get(WVAL) == "nil") else fill
    va = el.find(w("vertAlign"))
    if va is not None:
        d["valign"] = va.get(WVAL)
    lang = el.find(w("lang"))
    if lang is not None and lang.get(WVAL):
        d["lang"] = lang.get(WVAL)
    return d


def parse_ppr(el: Optional[etree._Element]) -> dict:
    d: dict = {}
    if el is None:
        return d
    ps = el.find(w("pStyle"))
    if ps is not None:
        d["pStyle"] = ps.get(WVAL)
    jc = el.find(w("jc"))
    if jc is not None:
        d["jc"] = jc.get(WVAL)
    ind = el.find(w("ind"))
    if ind is not None:
        i = {}
        for attr, key in (("left", "left"), ("start", "left"), ("right", "right"), ("end", "right"),
                          ("firstLine", "firstLine"), ("hanging", "hanging")):
            v = _measure(ind.get(w(attr)))
            if v is not None:
                i[key] = v
        d["ind"] = i
    sp = el.find(w("spacing"))
    if sp is not None:
        s = {}
        for attr in ("before", "after", "line", "beforeLines", "afterLines"):
            v = _measure(sp.get(w(attr)))
            if v is not None:
                s[attr] = v
        if sp.get(w("lineRule")):
            s["lineRule"] = sp.get(w("lineRule"))
        for attr in ("beforeAutospacing", "afterAutospacing"):
            if sp.get(w(attr)) is not None:
                s[attr] = sp.get(w(attr)).lower() not in OFF
        d["spacing"] = s
    tabs = el.find(w("tabs"))
    if tabs is not None:
        ops = []
        for t in tabs.findall(w("tab")):
            pos = _measure(t.get(w("pos")))
            if pos is None:
                continue
            ops.append((t.get(WVAL) or "left", pos, t.get(w("leader")) or "none"))
        d["tabs"] = ops
    num = el.find(w("numPr"))
    if num is not None:
        n = {}
        ilvl = num.find(w("ilvl"))
        nid = num.find(w("numId"))
        if ilvl is not None:
            n["ilvl"] = int(ilvl.get(WVAL, "0") or 0)
        if nid is not None:
            n["numId"] = nid.get(WVAL)
        d["numPr"] = n
    for tag in ("pageBreakBefore", "contextualSpacing"):
        t = _toggle(el.find(w(tag)))
        if t is not None:
            d[tag] = t
    return d


def merge_ppr(base: dict, add: dict) -> dict:
    out = dict(base)
    for k, v in add.items():
        if k == "ind":
            ind = dict(out.get("ind", {}))
            if "firstLine" in v:
                ind.pop("hanging", None)
            if "hanging" in v:
                ind.pop("firstLine", None)
            ind.update(v)
            out["ind"] = ind
        elif k == "spacing":
            sp = dict(out.get("spacing", {}))
            sp.update(v)
            out["spacing"] = sp
        elif k == "tabs":
            tabs = list(out.get("tabs", []))
            for kind, pos, leader in v:
                tabs = [t for t in tabs if abs(t[1] - pos) > 1]
                if kind != "clear":
                    tabs.append((kind, pos, leader))
            out["tabs"] = tabs
        elif k == "numPr":
            n = dict(out.get("numPr", {}))
            n.update(v)
            out["numPr"] = n
        else:
            out[k] = v
    return out


def merge_rpr(base: dict, add: dict) -> dict:
    out = dict(base)
    out.update({k: v for k, v in add.items() if k != "rStyle"})
    return out


# --------------------------------------------------------------------------- styles
@dataclass
class StyleDef:
    sid: str
    type: str
    based_on: Optional[str]
    ppr: dict
    rpr: dict
    tcpr: Optional[etree._Element] = None
    tblpr: Optional[etree._Element] = None
    conditional: Dict[str, dict] = field(default_factory=dict)  # type -> {ppr, rpr, tcpr}
    num_id: Optional[str] = None


class Styles:
    def __init__(self, root: Optional[etree._Element], theme: Dict[str, str]):
        self.theme = theme
        self.defs: Dict[str, StyleDef] = {}
        self.default: Dict[str, str] = {}
        self.doc_ppr: dict = {}
        self.doc_rpr: dict = {}
        self._cache: Dict[Tuple[str, str], object] = {}
        if root is None:
            return
        dd = root.find(w("docDefaults"))
        if dd is not None:
            self.doc_rpr = parse_rpr(dd.find(f"{w('rPrDefault')}/{w('rPr')}"), theme)
            self.doc_ppr = parse_ppr(dd.find(f"{w('pPrDefault')}/{w('pPr')}"))
        for st in root.findall(w("style")):
            sid = st.get(w("styleId"))
            if not sid:
                continue
            stype = st.get(w("type"), "paragraph")
            based = st.find(w("basedOn"))
            ppr_el = st.find(w("pPr"))
            sd = StyleDef(
                sid=sid,
                type=stype,
                based_on=based.get(WVAL) if based is not None else None,
                ppr=parse_ppr(ppr_el),
                rpr=parse_rpr(st.find(w("rPr")), theme),
                tcpr=st.find(w("tcPr")),
                tblpr=st.find(w("tblPr")),
            )
            sd.ppr.pop("pStyle", None)
            if ppr_el is not None:
                nid = ppr_el.find(f"{w('numPr')}/{w('numId')}")
                if nid is not None:
                    sd.num_id = nid.get(WVAL)
            for cond in st.findall(w("tblStylePr")):
                sd.conditional[cond.get(w("type"), "")] = {
                    "ppr": parse_ppr(cond.find(w("pPr"))),
                    "rpr": parse_rpr(cond.find(w("rPr")), theme),
                    "tcpr": cond.find(w("tcPr")),
                    "tblpr": cond.find(w("tblPr")),
                }
            self.defs[sid] = sd
            if (st.get(w("default")) or "").lower() in ("1", "true", "on"):
                self.default.setdefault(stype, sid)

    def chain(self, sid: Optional[str]) -> List[StyleDef]:
        out: List[StyleDef] = []
        seen = set()
        while sid and sid in self.defs and sid not in seen:
            seen.add(sid)
            out.append(self.defs[sid])
            sid = self.defs[sid].based_on
        out.reverse()
        return out

    def para_ppr(self, sid: Optional[str]) -> dict:
        key = ("ppr", sid or "")
        if key not in self._cache:
            d: dict = {}
            for sd in self.chain(sid):
                d = merge_ppr(d, sd.ppr)
            self._cache[key] = d
        return self._cache[key]  # type: ignore[return-value]

    def style_rpr(self, sid: Optional[str]) -> dict:
        key = ("rpr", sid or "")
        if key not in self._cache:
            d: dict = {}
            for sd in self.chain(sid):
                d = merge_rpr(d, sd.rpr)
            self._cache[key] = d
        return self._cache[key]  # type: ignore[return-value]

    def num_id_for_style(self, sid: Optional[str]) -> Optional[str]:
        for sd in reversed(self.chain(sid)):
            if sd.num_id:
                return sd.num_id
        return None

    def table_parts(self, sid: Optional[str]) -> Tuple[dict, dict, Dict[str, dict], List[etree._Element]]:
        """Merged (pPr, rPr, conditional formats, tblPr elements) for a table style chain."""
        ppr: dict = {}
        rpr: dict = {}
        cond: Dict[str, dict] = {}
        tblprs: List[etree._Element] = []
        for sd in self.chain(sid):
            ppr = merge_ppr(ppr, sd.ppr)
            rpr = merge_rpr(rpr, sd.rpr)
            if sd.tblpr is not None:
                tblprs.append(sd.tblpr)
            for ctype, parts in sd.conditional.items():
                c = cond.setdefault(ctype, {"ppr": {}, "rpr": {}, "tcpr": [], "tblpr": []})
                c["ppr"] = merge_ppr(c["ppr"], parts["ppr"])
                c["rpr"] = merge_rpr(c["rpr"], parts["rpr"])
                if parts["tcpr"] is not None:
                    c["tcpr"].append(parts["tcpr"])
                if parts["tblpr"] is not None:
                    c["tblpr"].append(parts["tblpr"])
            if sd.tcpr is not None:
                c = cond.setdefault("wholeTable", {"ppr": {}, "rpr": {}, "tcpr": [], "tblpr": []})
                c["tcpr"].insert(0, sd.tcpr)
        return ppr, rpr, cond, tblprs


def read_theme_fonts(root: Optional[etree._Element]) -> Dict[str, str]:
    fonts: Dict[str, str] = {}
    if root is None:
        return fonts
    for kind in ("major", "minor"):
        latin = root.find(f".//{q('a', kind + 'Font')}/{q('a', 'latin')}")
        if latin is not None and latin.get("typeface"):
            fonts[kind] = latin.get("typeface")
    return fonts


# --------------------------------------------------------------------------- run collection
@dataclass
class _Ctx:
    part: str
    table_ppr: List[dict] = field(default_factory=list)
    table_rpr: List[dict] = field(default_factory=list)
    in_header: bool = False
    note_label: Optional[str] = None


@dataclass
class _Field:
    instr: str = ""
    result: bool = False

    @property
    def code(self) -> str:
        parts = self.instr.strip().split()
        return parts[0].upper() if parts else ""


class _Collector:
    """Accumulates the inline content of one Word paragraph, split at breaks."""

    def __init__(self) -> None:
        self.segments: List[List] = [[]]
        self.breaks: List[str] = []  # kind of break *after* segment i
        self.extra_blocks: List[Block] = []
        self.has_page_field = False

    def add_text(self, text: str, style: RunStyle) -> None:
        if not text:
            return
        seg = self.segments[-1]
        if seg and isinstance(seg[-1], TextRun) and seg[-1].style == style:
            seg[-1].text += text
        else:
            seg.append(TextRun(text, style))

    def add_image(self, img: ImageRun) -> None:
        self.segments[-1].append(img)

    def add_break(self, kind: str) -> None:
        self.breaks.append(kind)
        self.segments.append([])


# --------------------------------------------------------------------------- reader
class DocxReader:
    def __init__(self, data: bytes):
        self.pkg = Package(data)
        self.main = self.pkg.main_part
        self.root = self.pkg.xml(self.main)
        if self.root is None or self.root.find(w("body")) is None:
            from .ooxml import PackageError

            raise PackageError("Belgede gövde (w:body) bulunamadı.")
        self.theme = read_theme_fonts(self.pkg.xml(self.pkg.related(self.main, "theme")))
        self.styles = Styles(self.pkg.xml(self.pkg.related(self.main, "styles")), self.theme)
        self.numbering = Numbering(self.pkg.xml(self.pkg.related(self.main, "numbering")))
        settings = self.pkg.xml(self.pkg.related(self.main, "settings"))
        self.default_tab = 35.4
        self.doc_lang = self.styles.doc_rpr.get("lang", "tr-TR")
        if settings is not None:
            dt = settings.find(w("defaultTabStop"))
            if dt is not None and _measure(dt.get(WVAL)):
                self.default_tab = max(7.2, _pt(_measure(dt.get(WVAL))))
        self.doc = Document()
        self.fields: List[_Field] = []
        self.notes: List[Tuple[str, str, str]] = []  # (kind, id, label)
        self.note_parts = {
            "footnote": self.pkg.related(self.main, "footnotes"),
            "endnote": self.pkg.related(self.main, "endnotes"),
        }
        self._meta: Dict[int, Tuple[Optional[str], bool, bool, bool]] = {}
        self._image_count = 0

    # ------------------------------------------------------------------ public
    def read(self) -> Document:
        body = self.root.find(w("body"))
        sect = self._first_section(body)
        self.doc.page = self._page_setup(sect)
        self.doc.default_style = self._to_style(merge_rpr(self.styles.doc_rpr, self.styles.style_rpr(self.styles.default.get("paragraph"))))
        self._headers_footers(sect)

        ctx = _Ctx(part=self.main)
        blocks = self._blocks(list(body), ctx, top_level=True)
        self._apply_contextual_spacing(blocks)
        blocks.extend(self._notes_section())
        while blocks and isinstance(blocks[-1], PageBreak):
            blocks.pop()
        self.doc.body = blocks or [Paragraph(mark_style=self.doc.default_style)]
        return self.doc

    # ------------------------------------------------------------------ structure
    def _children(self, elements: Iterable[etree._Element]) -> Iterable[etree._Element]:
        """Flatten block-level wrappers (sdt, customXml) and tracked moves/insertions."""
        for el in elements:
            tag = el.tag
            if tag == w("sdt"):
                content = el.find(w("sdtContent"))
                if content is not None:
                    yield from self._children(content)
            elif tag in (w("customXml"), w("ins"), w("moveTo"), w("smartTag")):
                yield from self._children(el)
            elif tag in (w("del"), w("moveFrom")):
                continue
            else:
                yield el

    def _blocks(self, elements: Iterable[etree._Element], ctx: _Ctx, top_level: bool = False) -> List[Block]:
        out: List[Block] = []
        for el in self._children(elements):
            if el.tag == w("p"):
                out.extend(self._paragraph(el, ctx))
                sect = el.find(f"{w('pPr')}/{w('sectPr')}")
                if top_level and sect is not None:
                    stype = sect.find(w("type"))
                    kind = stype.get(WVAL) if stype is not None else "nextPage"
                    if kind in ("nextPage", "oddPage", "evenPage"):
                        out.append(PageBreak(style=self.doc.default_style))
            elif el.tag == w("tbl"):
                out.extend(self._table(el, ctx))
            elif el.tag == w("altChunk"):
                self.doc.warn("Belgeye gömülü dış içerik (altChunk) aktarılamadı.")
        return out

    # ------------------------------------------------------------------ sections
    def _first_section(self, body: etree._Element) -> Optional[etree._Element]:
        for el in body.iter(w("sectPr")):
            return el
        return None

    def _page_setup(self, sect: Optional[etree._Element]) -> PageSetup:
        page = PageSetup()
        if sect is None:
            return page
        sz = sect.find(w("pgSz"))
        if sz is not None:
            width = _measure(sz.get(w("w"))) or 11906
            height = _measure(sz.get(w("h"))) or 16838
            landscape = (sz.get(w("orient")) == "landscape") or width > height
            short, long_ = sorted((width, height))
            best = None
            for (pw, ph), media in PAPER_TWIPS:
                diff = abs(pw - short) + abs(ph - long_)
                if best is None or diff < best[0]:
                    best = (diff, media)
            page.media = best[1] if best and best[0] <= 120 else MEDIA_A4
            if not best or best[0] > 120:
                self.doc.warn("Kâğıt boyutu UYAP'ta desteklenmiyor; A4 kullanıldı.")
            page.landscape = landscape
        mar = sect.find(w("pgMar"))
        if mar is not None:
            gutter = _pt(_measure(mar.get(w("gutter"))))
            page.left = _pt(_measure(mar.get(w("left")))) + gutter or page.left
            page.right = _pt(_measure(mar.get(w("right")))) or page.right
            page.top = abs(_pt(_measure(mar.get(w("top"))))) or page.top
            page.bottom = abs(_pt(_measure(mar.get(w("bottom"))))) or page.bottom
            if mar.get(w("header")) is not None:
                page.header_offset = _pt(_measure(mar.get(w("header"))))
            if mar.get(w("footer")) is not None:
                page.footer_offset = _pt(_measure(mar.get(w("footer"))))
        cols = sect.find(w("cols"))
        if cols is not None and int(cols.get(w("num"), "1") or 1) > 1:
            self.doc.warn("Çok sütunlu sayfa düzeni UYAP'ta desteklenmiyor; metin tek sütuna aktarıldı.")
        return page

    def _headers_footers(self, sect: Optional[etree._Element]) -> None:
        if sect is None:
            return
        title_pg = _toggle(sect.find(w("titlePg"))) or False
        refs: Dict[Tuple[str, str], str] = {}
        for kind in ("header", "footer"):
            for ref in sect.findall(w(f"{kind}Reference")):
                rid = ref.get(q("r", "id"))
                rel = self.pkg.rels(self.main).get(rid)
                if rel and not rel["external"]:
                    refs[(kind, ref.get(WVAL, "default"))] = rel["target"]

        for kind in ("header", "footer"):
            part = refs.get((kind, "default"))
            if part is None:
                if (kind, "first") in refs:
                    self.doc.warn("Yalnızca ilk sayfaya ait üst/alt bilgi UYAP'ta desteklenmiyor; aktarılmadı.")
                continue
            root = self.pkg.xml(part)
            if root is None:
                continue
            ctx = _Ctx(part=part, in_header=True)
            paragraphs, page_numbers = self._header_paragraphs(root, ctx)
            if kind == "header":
                self.doc.header = paragraphs
                self.doc.header_start_page = 2 if title_pg else 1
            else:
                self.doc.footer = paragraphs
            if page_numbers:
                self.doc.footer_page_numbers = True
                if kind == "header":
                    self.doc.warn("Üst bilgideki sayfa numarası UYAP'ın sayfa numaralandırmasıyla alt bilgiye taşındı.")
        if title_pg and (self.doc.header or self.doc.footer):
            self.doc.warn("İlk sayfası farklı üst/alt bilgi tam desteklenmiyor.")

    def _header_paragraphs(self, root: etree._Element, ctx: _Ctx) -> Tuple[List[Paragraph], bool]:
        out: List[Paragraph] = []
        page_numbers = False
        for el in self._children(list(root)):
            if el.tag == w("p"):
                col = self._collect(el, ctx)
                if col.has_page_field:
                    page_numbers = True
                    continue
                out.extend(b for b in self._paragraph(el, ctx, collector=col) if isinstance(b, Paragraph))
            elif el.tag == w("tbl"):
                for block in self._table(el, ctx):
                    out.extend(self._flatten_table(block))
                self.doc.warn("Üst/alt bilgideki tablo, paragraflara dönüştürüldü.")
        # Drop trailing empty paragraphs Word always keeps in header parts.
        while out and not out[-1].inlines:
            out.pop()
        return out, page_numbers

    # ------------------------------------------------------------------ paragraph
    def _effective_ppr(self, p: etree._Element, ctx: _Ctx) -> Tuple[dict, Optional[str], dict]:
        ppr_el = p.find(w("pPr"))
        direct = parse_ppr(ppr_el)
        sid = direct.get("pStyle") or self.styles.default.get("paragraph")
        style_ppr = self.styles.para_ppr(sid)

        num_from_style = "numPr" not in direct or "numId" not in direct.get("numPr", {})
        num = merge_ppr(style_ppr, direct).get("numPr", {})
        num_id = num.get("numId")
        if num_id is None and num_from_style:
            num_id = self.styles.num_id_for_style(sid)
        ilvl = num.get("ilvl", 0)
        level_ppr: dict = {}
        if num_id and num_id != "0":
            lvl = self.numbering.level(num_id, ilvl, self.styles.num_id_for_style)
            if lvl is not None:
                level_ppr = parse_ppr(lvl.ppr)
        else:
            num_id = None

        eff = dict(self.styles.doc_ppr)
        for tp in ctx.table_ppr:
            eff = merge_ppr(eff, tp)
        if num_from_style:
            eff = merge_ppr(eff, level_ppr)
            eff = merge_ppr(eff, style_ppr)
        else:
            eff = merge_ppr(eff, style_ppr)
            eff = merge_ppr(eff, level_ppr)
        eff = merge_ppr(eff, direct)
        eff["numPr"] = {"numId": num_id, "ilvl": ilvl} if num_id else {}
        return eff, sid, direct

    def _base_rpr(self, sid: Optional[str], ctx: _Ctx) -> dict:
        d = dict(self.styles.doc_rpr)
        for tr in ctx.table_rpr:
            d = merge_rpr(d, tr)
        return merge_rpr(d, self.styles.style_rpr(sid))

    def _run_rpr(self, base: dict, rpr_el: Optional[etree._Element]) -> dict:
        direct = parse_rpr(rpr_el, self.theme)
        d = base
        rstyle = direct.get("rStyle")
        if rstyle:
            d = merge_rpr(d, self.styles.style_rpr(rstyle))
        return merge_rpr(d, direct)

    def _to_style(self, d: dict) -> RunStyle:
        half = d.get("size", DEFAULT_HALF_POINTS)
        size = int(half / 2.0 + 0.5)  # UYAP only accepts integer point sizes
        background = _argb(d.get("highlight")) if d.get("highlight") else _argb(d.get("shd"))
        color = _argb(d.get("color"))
        return RunStyle(
            family=d.get("font") or self.styles.doc_rpr.get("font") or DEFAULT_FONT,
            size=max(1, size),
            bold=bool(d.get("bold")),
            italic=bool(d.get("italic")),
            underline=bool(d.get("underline")),
            strike=bool(d.get("strike")),
            superscript=d.get("valign") == "superscript",
            subscript=d.get("valign") == "subscript",
            color=color,
            background=background,
        )

    def _transform(self, text: str, d: dict) -> str:
        if d.get("caps") or d.get("smallcaps"):
            lang = (d.get("lang") or self.doc_lang or "").lower()
            return tr_upper(text) if lang.startswith("tr") or not lang else text.upper()
        return text

    def _collect(self, p: etree._Element, ctx: _Ctx, eff_sid: Optional[str] = None) -> _Collector:
        if eff_sid is None:
            _, eff_sid, _ = self._effective_ppr(p, ctx)
        base = self._base_rpr(eff_sid, ctx)
        col = _Collector()
        self._walk_inline(list(p), base, ctx, col)
        return col

    def _paragraph(self, p: etree._Element, ctx: _Ctx, collector: Optional[_Collector] = None) -> List[Block]:
        eff, sid, direct = self._effective_ppr(p, ctx)
        base_rpr = self._base_rpr(sid, ctx)
        ppr_el = p.find(w("pPr"))
        mark_rpr = self._run_rpr(base_rpr, ppr_el.find(w("rPr")) if ppr_el is not None else None)
        mark_style = self._to_style(mark_rpr)

        # Numbering label
        label_inlines: List[TextRun] = []
        num = eff.get("numPr") or {}
        if num.get("numId"):
            res = self.numbering.next_label(num["numId"], num.get("ilvl", 0), self.styles.num_id_for_style)
            if res is not None:
                text, level = res
                lrpr = merge_rpr(mark_rpr, parse_rpr(level.rpr, self.theme))
                if level.fmt == "bullet":
                    lrpr = dict(lrpr)
                    lrpr["font"] = mark_rpr.get("font") or lrpr.get("font")
                if text:
                    lstyle = self._to_style(lrpr)
                    suffix = {"tab": "\t", "space": " "}.get(level.suffix, "")
                    label_inlines.append(TextRun(text + suffix, lstyle))

        col = collector or self._collect(p, ctx, sid)

        blocks: List[Block] = []
        if eff.get("pageBreakBefore"):
            blocks.append(PageBreak(style=mark_style))

        segments = col.segments
        n = len(segments)
        # Paragraph-level geometry
        ind = eff.get("ind", {})
        left = _pt(ind.get("left"))
        right = _pt(ind.get("right"))
        first = _pt(ind.get("firstLine"))
        hanging = _pt(ind.get("hanging"))
        sp = eff.get("spacing", {})
        above = AUTO_SPACING if sp.get("beforeAutospacing") else _pt(sp.get("before"))
        below = AUTO_SPACING if sp.get("afterAutospacing") else _pt(sp.get("after"))
        if "before" not in sp and "beforeLines" in sp:
            above = sp["beforeLines"] / 100.0 * mark_style.size * NATURAL_LINE_FACTOR
        if "after" not in sp and "afterLines" in sp:
            below = sp["afterLines"] / 100.0 * mark_style.size * NATURAL_LINE_FACTOR
        alignment = JC_MAP.get(eff.get("jc") or "left", ALIGN_LEFT)
        word_tabs = eff.get("tabs", [])

        for i, seg in enumerate(segments):
            inlines = list(seg)
            first_seg = i == 0
            last_seg = i == n - 1
            if first_seg and label_inlines:
                inlines = label_inlines + inlines
            sizes = [r.style.size for r in inlines if isinstance(r, TextRun) and r.text.strip()] or [mark_style.size]
            para = Paragraph(inlines=inlines, mark_style=mark_style, alignment=alignment)
            para.right_indent = max(0.0, right)
            if first_seg:
                if hanging > 0:
                    para.left_indent = max(0.0, left - hanging)
                    para.hanging = left - para.left_indent
                else:
                    para.left_indent = max(0.0, left)
                    para.first_line_indent = first
            else:
                para.left_indent = max(0.0, left)
            para.space_above = above if first_seg else 0.0
            para.space_below = below if last_seg else 0.0
            para.line_spacing = self._line_spacing(sp, max(sizes))
            if any(isinstance(r, TextRun) and "\t" in r.text for r in inlines):
                para.tabs = self._tab_stops(word_tabs, para.left_indent, left if (first_seg and hanging > 0) else None)
            blocks.append(para)
            self._meta[id(para)] = (sid, bool(eff.get("contextualSpacing")), first_seg, last_seg)
            if i < len(col.breaks) and col.breaks[i] == "page":
                blocks.append(PageBreak(style=mark_style))

        blocks.extend(col.extra_blocks)
        return blocks

    def _line_spacing(self, sp: dict, size: float) -> float:
        line = sp.get("line")
        if line is None:
            return 0.0
        rule = sp.get("lineRule", "auto")
        if rule == "auto":
            return round(max(0.0, line / 240.0 - 1.0), 4)
        height = line / 20.0
        natural = size * NATURAL_LINE_FACTOR
        if rule == "atLeast" and height <= natural:
            return 0.0
        return round(max(0.0, height / natural - 1.0), 4)

    def _tab_stops(self, word_tabs: List[tuple], swing_left: float, hanging_stop: Optional[float]) -> List[TabStop]:
        """Word tab positions are measured from the text margin; Swing's from the left indent."""
        text_width = self.doc.page.text_width
        stops: List[Tuple[float, int, int]] = []
        for kind, pos, leader in word_tabs:
            if kind in ("bar", "clear"):
                continue
            stops.append((_pt(pos), TAB_ALIGN_MAP.get(kind, TAB_ALIGN_LEFT), TAB_LEADER_MAP.get(leader, TAB_LEAD_NONE)))
        if hanging_stop is not None and all(abs(s[0] - hanging_stop) > 0.5 for s in stops):
            stops.append((hanging_stop, TAB_ALIGN_LEFT, TAB_LEAD_NONE))
        stops.sort()
        # Word continues with default stops after the last explicit one.
        last = max([s[0] for s in stops] + [swing_left])
        pos = (int(last / self.default_tab) + 1) * self.default_tab
        while pos <= text_width + 0.1:
            stops.append((pos, TAB_ALIGN_LEFT, TAB_LEAD_NONE))
            pos += self.default_tab
        result = []
        for absolute, align, leader in stops:
            rel = round(absolute - swing_left, 3)
            if rel > 0:
                result.append(TabStop(rel, align, leader))
        return result

    def _apply_contextual_spacing(self, blocks: List[Block]) -> None:
        prev: Optional[Paragraph] = None
        for b in blocks:
            if not isinstance(b, Paragraph):
                prev = None
                continue
            if prev is not None:
                pm, bm = self._meta.get(id(prev)), self._meta.get(id(b))
                if pm and bm and pm[0] == bm[0] and pm[3] and bm[2]:
                    if pm[1]:
                        prev.space_below = 0.0
                    if bm[1]:
                        b.space_above = 0.0
            prev = b

    # ------------------------------------------------------------------ inline content
    def _walk_inline(self, elements: Iterable[etree._Element], base: dict, ctx: _Ctx, col: _Collector) -> None:
        for el in elements:
            tag = el.tag
            if not isinstance(tag, str):
                continue
            if tag == w("r"):
                self._run(el, base, ctx, col)
            elif tag in (w("hyperlink"), w("smartTag"), w("ins"), w("moveTo"), w("customXml"), w("dir"), w("bdo")):
                self._walk_inline(list(el), base, ctx, col)
            elif tag == w("sdt"):
                content = el.find(w("sdtContent"))
                if content is not None:
                    self._walk_inline(list(content), base, ctx, col)
            elif tag == w("fldSimple"):
                fld = _Field(instr=el.get(w("instr"), ""), result=True)
                if ctx.in_header and fld.code in ("PAGE", "NUMPAGES", "SECTIONPAGES"):
                    col.has_page_field = True
                    continue
                self._walk_inline(list(el), base, ctx, col)
            elif tag in (q("m", "oMathPara"), q("m", "oMath")):
                text = "".join(t.text or "" for t in el.iter(q("m", "t")))
                col.add_text(text, self._to_style(base))
            elif tag == q("mc", "AlternateContent"):
                self._walk_inline(self._choose_alternate(el), base, ctx, col)

    def _choose_alternate(self, el: etree._Element) -> List[etree._Element]:
        for choice in el.findall(q("mc", "Choice")):
            if choice.find(f".//{w('drawing')}") is not None or len(choice):
                return list(choice)
        fb = el.find(q("mc", "Fallback"))
        return list(fb) if fb is not None else []

    def _field_hidden(self) -> bool:
        return any(not f.result for f in self.fields)

    def _run(self, r: etree._Element, base: dict, ctx: _Ctx, col: _Collector) -> None:
        rpr_d = self._run_rpr(base, r.find(w("rPr")))
        if rpr_d.get("vanish"):
            # Hidden text; still track field structure so results stay balanced.
            for child in r:
                self._field_event(child, ctx, col)
            return
        style = self._to_style(rpr_d)
        for child in r:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            if tag in (w("fldChar"), w("instrText")):
                self._field_event(child, ctx, col)
                continue
            if self._field_hidden():
                continue
            if tag == w("t"):
                col.add_text(self._transform(child.text or "", rpr_d), style)
            elif tag in (w("tab"), w("ptab")):
                col.add_text("\t", style)
            elif tag == w("br"):
                kind = child.get(w("type"))
                col.add_break("page" if kind == "page" else "line")
            elif tag == w("cr"):
                col.add_break("line")
            elif tag == w("noBreakHyphen"):
                col.add_text("-", style)
            elif tag == w("sym"):
                ch = child.get(w("char"), "")
                try:
                    char = chr(int(ch, 16))
                except ValueError:
                    continue
                col.add_text(map_symbol_char(char, child.get(w("font"))), style)
            elif tag == w("drawing"):
                self._drawing(child, style, ctx, col)
            elif tag in (w("pict"), w("object")):
                self._vml(child, style, ctx, col)
            elif tag == q("mc", "AlternateContent"):
                for alt in self._choose_alternate(child):
                    if alt.tag == w("drawing"):
                        self._drawing(alt, style, ctx, col)
                    elif alt.tag in (w("pict"), w("object")):
                        self._vml(alt, style, ctx, col)
            elif tag in (w("footnoteReference"), w("endnoteReference")):
                kind = "footnote" if tag == w("footnoteReference") else "endnote"
                if child.get(w("customMarkFollows")) in ("1", "true"):
                    continue
                label = str(len(self.notes) + 1)
                self.notes.append((kind, child.get(w("id")), label))
                col.add_text(label, style.with_(superscript=True, subscript=False))
            elif tag in (w("footnoteRef"), w("endnoteRef")):
                if ctx.note_label:
                    col.add_text(ctx.note_label, style.with_(superscript=True, subscript=False))
            elif tag == w("delText"):
                continue

    def _field_event(self, el: etree._Element, ctx: _Ctx, col: _Collector) -> None:
        if el.tag == w("fldChar"):
            kind = el.get(w("fldCharType"))
            if kind == "begin":
                self.fields.append(_Field())
            elif kind == "separate" and self.fields:
                self.fields[-1].result = True
                if ctx.in_header and self.fields[-1].code in ("PAGE", "NUMPAGES", "SECTIONPAGES"):
                    col.has_page_field = True
            elif kind == "end" and self.fields:
                fld = self.fields.pop()
                if ctx.in_header and fld.code in ("PAGE", "NUMPAGES", "SECTIONPAGES"):
                    col.has_page_field = True
        elif el.tag == w("instrText") and self.fields and not self.fields[-1].result:
            self.fields[-1].instr += el.text or ""

    # ------------------------------------------------------------------ images & shapes
    def _image_from_rel(self, rid: Optional[str], ctx: _Ctx, width: float, height: float,
                        crop=None, style: Optional[RunStyle] = None) -> Optional[ImageRun]:
        if not rid:
            return None
        rel = self.pkg.rels(ctx.part).get(rid)
        if rel is None:
            return None
        if rel["external"]:
            self.doc.warn("Bağlantılı (gömülü olmayan) resimler aktarılamadı.")
            return None
        try:
            raw = self.pkg.read(rel["target"])
        except KeyError:
            return None
        if width <= 0 or height <= 0:
            px = images.pixel_size(raw)
            if px:
                width, height = px[0] * 0.75, px[1] * 0.75
            else:
                width, height = 100.0, 100.0
        # Keep within the printable area, preserving the aspect ratio (UYAP clamps too).
        page = self.doc.page
        scale = min(1.0, page.text_width / width, page.text_height / height)
        width, height = width * scale, height * scale
        try:
            data = images.prepare_image(raw, width, height, crop)
        except images.ImageError:
            self.doc.warn("Bazı resimler (ör. EMF/WMF vektör çizimleri) dönüştürülemedi ve atlandı.")
            return None
        self._image_count += 1
        return ImageRun(data=data, width=round(width, 2), height=round(height, 2), style=style or RunStyle())

    def _drawing(self, d: etree._Element, style: RunStyle, ctx: _Ctx, col: _Collector) -> None:
        holder = d.find(q("wp", "inline"))
        if holder is None:
            holder = d.find(q("wp", "anchor"))
            if holder is None:
                return
            self.doc.warn("Metin akışından bağımsız (kayan) resim/şekiller satır içine yerleştirildi.")
        doc_pr = holder.find(q("wp", "docPr"))
        if doc_pr is not None and doc_pr.get("hidden") in ("1", "true"):
            return
        ext = holder.find(q("wp", "extent"))
        width = height = 0.0
        if ext is not None:
            width = int(ext.get("cx", "0")) / 12700.0
            height = int(ext.get("cy", "0")) / 12700.0
        graphic = holder.find(f"{q('a', 'graphic')}/{q('a', 'graphicData')}")
        if graphic is None:
            return
        pics = list(graphic.iter(q("pic", "pic")))
        for pic in pics:
            blip = pic.find(f".//{q('a', 'blip')}")
            if blip is None:
                continue
            pw, ph = width, height
            if len(pics) > 1:
                xext = pic.find(f".//{q('a', 'xfrm')}/{q('a', 'ext')}")
                if xext is not None:
                    pw, ph = int(xext.get("cx", "0")) / 12700.0, int(xext.get("cy", "0")) / 12700.0
            crop = None
            src = pic.find(f".//{q('a', 'srcRect')}")
            if src is not None:
                crop = tuple(int(src.get(k, "0") or 0) / 100000.0 for k in ("l", "t", "r", "b"))
            img = self._image_from_rel(blip.get(q("r", "embed")) or blip.get(q("r", "link")), ctx, pw, ph, crop, style)
            if img:
                col.add_image(img)
        for txbx in graphic.iter(w("txbxContent")):
            col.extra_blocks.extend(self._blocks(list(txbx), ctx))
            self.doc.warn("Metin kutularının içeriği, ilgili paragrafın altına normal metin olarak aktarıldı.")
        uri = graphic.get("uri", "")
        if not pics and "chart" in uri:
            self.doc.warn("Grafik (chart) nesneleri aktarılamadı.")
        elif not pics and "diagram" in uri:
            self.doc.warn("SmartArt diyagramları aktarılamadı.")

    def _vml(self, el: etree._Element, style: RunStyle, ctx: _Ctx, col: _Collector) -> None:
        for shape in el.iter(q("v", "shape"), q("v", "rect"), q("v", "roundrect")):
            imgdata = shape.find(q("v", "imagedata"))
            if imgdata is not None:
                rid = imgdata.get(q("r", "id")) or imgdata.get(q("o", "relid"))
                css = shape.get("style", "")
                width = _css_length_pt(css, "width") or 0.0
                height = _css_length_pt(css, "height") or 0.0
                img = self._image_from_rel(rid, ctx, width, height, None, style)
                if img:
                    col.add_image(img)
            for txbx in shape.iter(w("txbxContent")):
                col.extra_blocks.extend(self._blocks(list(txbx), ctx))
                self.doc.warn("Metin kutularının içeriği, ilgili paragrafın altına normal metin olarak aktarıldı.")

    # ------------------------------------------------------------------ tables
    def _table(self, tbl: etree._Element, ctx: _Ctx) -> List[Block]:
        tblpr = tbl.find(w("tblPr"))
        style_el = tblpr.find(w("tblStyle")) if tblpr is not None else None
        sid = style_el.get(WVAL) if style_el is not None else self.styles.default.get("table")
        t_ppr, t_rpr, cond, style_tblprs = self.styles.table_parts(sid)
        look = self._table_look(tblpr)
        band_rows = band_cols = 1
        for tp in style_tblprs + ([tblpr] if tblpr is not None else []):
            rb = tp.find(w("tblStyleRowBandSize"))
            cb = tp.find(w("tblStyleColBandSize"))
            if rb is not None:
                band_rows = max(1, int(rb.get(WVAL, "1") or 1))
            if cb is not None:
                band_cols = max(1, int(cb.get(WVAL, "1") or 1))

        grid = [(_measure(gc.get(w("w"))) or 0.0) / 20.0 for gc in tbl.findall(f"{w('tblGrid')}/{w('gridCol')}")]

        # Collect logical rows: list of (grid_start, span, tc element or None, vmerge, shading)
        raw_rows: List[List[dict]] = []
        for tr in self._children(list(tbl)):
            if tr.tag != w("tr"):
                continue
            trpr = tr.find(w("trPr"))
            before = after = 0
            if trpr is not None:
                gb, ga = trpr.find(w("gridBefore")), trpr.find(w("gridAfter"))
                before = int(gb.get(WVAL, "0") or 0) if gb is not None else 0
                after = int(ga.get(WVAL, "0") or 0) if ga is not None else 0
            cells: List[dict] = []
            col = 0
            if before:
                cells.append({"start": 0, "span": before, "tc": None})
                col = before
            for tc in self._children(list(tr)):
                if tc.tag != w("tc"):
                    continue
                tcpr = tc.find(w("tcPr"))
                span = 1
                vmerge = None
                width = None
                if tcpr is not None:
                    gs = tcpr.find(w("gridSpan"))
                    if gs is not None:
                        span = max(1, int(gs.get(WVAL, "1") or 1))
                    vm = tcpr.find(w("vMerge"))
                    if vm is not None:
                        vmerge = vm.get(WVAL) or "continue"
                    tcw = tcpr.find(w("tcW"))
                    if tcw is not None and tcw.get(w("type"), "dxa") == "dxa":
                        width = (_measure(tcw.get(w("w"))) or 0.0) / 20.0
                cells.append({"start": col, "span": span, "tc": tc, "vmerge": vmerge, "width": width})
                col += span
            if after:
                cells.append({"start": col, "span": after, "tc": None})
                col += after
            raw_rows.append(cells)

        if not raw_rows:
            return []
        ncols = max(max((c["start"] + c["span"] for c in row), default=0) for row in raw_rows)
        if len(grid) < ncols or sum(grid) <= 0:
            widths = [0.0] * ncols
            for row in raw_rows:
                for c in row:
                    if c.get("width") and c["span"] == 1 and c["start"] < ncols:
                        widths[c["start"]] = max(widths[c["start"]], c["width"])
            missing = [i for i, v in enumerate(widths) if v <= 0]
            if missing:
                rest = max(0.0, self.doc.page.text_width - sum(widths))
                for i in missing:
                    widths[i] = rest / len(missing) if rest > 0 else self.doc.page.text_width / ncols
            grid = widths
        grid = grid[:ncols] if len(grid) >= ncols else grid + [grid[-1] if grid else 50.0] * (ncols - len(grid))
        total = sum(grid) or 1.0
        scale = min(1.0, self.doc.page.text_width / total)
        grid = [g * scale for g in grid]

        border = self._table_border(tblpr, style_tblprs, raw_rows)

        nrows = len(raw_rows)
        built: List[Tuple[Tuple[Tuple[int, int], ...], Row]] = []
        for r_index, row in enumerate(raw_rows):
            # pad to the full grid
            end = max((c["start"] + c["span"] for c in row), default=0)
            if end < ncols:
                row = row + [{"start": end, "span": ncols - end, "tc": None}]
            out_row = Row()
            for c in row:
                types = self._cell_types(r_index, nrows, c["start"], c["span"], ncols, look, band_rows, band_cols)
                cell = Cell()
                if c["tc"] is not None and c.get("vmerge") != "continue":
                    sub = _Ctx(part=ctx.part, in_header=ctx.in_header,
                               table_ppr=ctx.table_ppr + [t_ppr] + [cond[t]["ppr"] for t in types if t in cond],
                               table_rpr=ctx.table_rpr + [t_rpr] + [cond[t]["rpr"] for t in types if t in cond])
                    blocks = self._blocks(list(c["tc"]), sub)
                    for b in blocks:
                        if isinstance(b, Paragraph):
                            cell.paragraphs.append(b)
                        elif isinstance(b, Table):
                            cell.paragraphs.extend(self._flatten_table(b))
                            self.doc.warn("İç içe tablolar UYAP'ta desteklenmiyor; iç tablo paragraflara dönüştürüldü.")
                cell.background = self._cell_shading(c["tc"], [cond[t]["tcpr"] for t in ["wholeTable"] + types if t in cond])
                if not cell.paragraphs:
                    mark = self._to_style(self._base_rpr(self.styles.default.get("paragraph"), _Ctx(part=ctx.part, table_rpr=[t_rpr])))
                    cell.paragraphs.append(Paragraph(mark_style=mark))
                out_row.cells.append(cell)
            structure = tuple((c["start"], c["span"]) for c in row)
            built.append((structure, out_row))

        if any(c["span"] > 1 for row in raw_rows for c in row) or any(c.get("vmerge") for row in raw_rows for c in row):
            self.doc.warn("Birleştirilmiş tablo hücreleri, UYAP'ta hücre birleştirme olmadığı için ardışık tablolarla taklit edildi.")

        # Rows with different cell structures cannot share a UYAP table (no colspan) → split.
        tables: List[Block] = []
        current: Optional[Table] = None
        current_structure = None
        for structure, row in built:
            if current is None or structure != current_structure:
                widths = [sum(grid[s:s + span]) for s, span in structure]
                current = Table(column_widths=widths, border=border)
                current_structure = structure
                tables.append(current)
            current.rows.append(row)
        return tables

    def _flatten_table(self, table: Block) -> List[Paragraph]:
        out: List[Paragraph] = []
        if isinstance(table, Table):
            for row in table.rows:
                for cell in row.cells:
                    out.extend(cell.paragraphs)
        elif isinstance(table, Paragraph):
            out.append(table)
        return out

    @staticmethod
    def _table_look(tblpr: Optional[etree._Element]) -> Dict[str, bool]:
        look = {"firstRow": True, "lastRow": False, "firstColumn": True, "lastColumn": False, "noHBand": False, "noVBand": True}
        el = tblpr.find(w("tblLook")) if tblpr is not None else None
        if el is None:
            return look
        val = el.get(WVAL)
        if val:
            try:
                bits = int(val, 16)
                look.update(firstRow=bool(bits & 0x20), lastRow=bool(bits & 0x40), firstColumn=bool(bits & 0x80),
                            lastColumn=bool(bits & 0x100), noHBand=bool(bits & 0x200), noVBand=bool(bits & 0x400))
            except ValueError:
                pass
        for key in look:
            attr = el.get(w(key))
            if attr is not None:
                look[key] = attr.lower() not in OFF
        return look

    @staticmethod
    def _cell_types(r: int, nrows: int, start: int, span: int, ncols: int, look: Dict[str, bool],
                    band_rows: int, band_cols: int) -> List[str]:
        types: List[str] = []
        first_row = look["firstRow"] and r == 0
        last_row = look["lastRow"] and r == nrows - 1 and nrows > 1
        first_col = look["firstColumn"] and start == 0
        last_col = look["lastColumn"] and start + span == ncols and ncols > 1
        if not look["noVBand"] and not (first_col or last_col):
            idx = (start - (1 if look["firstColumn"] else 0)) // band_cols
            types.append("band1Vert" if idx % 2 == 0 else "band2Vert")
        if not look["noHBand"] and not (first_row or last_row):
            idx = (r - (1 if look["firstRow"] else 0)) // band_rows
            types.append("band1Horz" if idx % 2 == 0 else "band2Horz")
        if first_col:
            types.append("firstCol")
        if last_col:
            types.append("lastCol")
        if first_row:
            types.append("firstRow")
        if last_row:
            types.append("lastRow")
        return types

    def _cell_shading(self, tc: Optional[etree._Element], style_tcprs: List[List[etree._Element]]) -> Optional[int]:
        fill = None
        for group in style_tcprs:
            for tcpr in group:
                shd = tcpr.find(w("shd"))
                if shd is not None:
                    fill = shd.get(w("fill"))
        if tc is not None:
            shd = tc.find(f"{w('tcPr')}/{w('shd')}")
            if shd is not None:
                fill = shd.get(w("fill"))
        return _argb(fill)

    def _table_border(self, tblpr: Optional[etree._Element], style_tblprs: List[etree._Element],
                      rows: List[List[dict]]) -> str:
        sides: Dict[str, bool] = {}
        for tp in style_tblprs + ([tblpr] if tblpr is not None else []):
            borders = tp.find(w("tblBorders"))
            if borders is None:
                continue
            for side in ("top", "left", "start", "bottom", "right", "end", "insideH", "insideV"):
                el = borders.find(w(side))
                if el is not None:
                    sides[side] = (el.get(WVAL) or "none") not in ("none", "nil")
        outer = any(sides.get(s) for s in ("top", "left", "start", "bottom", "right", "end"))
        inner = sides.get("insideH") or sides.get("insideV")
        if not inner:
            cells = [c["tc"] for row in rows for c in row if c.get("tc") is not None]
            bordered = 0
            for tc in cells:
                tcb = tc.find(f"{w('tcPr')}/{w('tcBorders')}")
                if tcb is not None and any((b.get(WVAL) or "none") not in ("none", "nil") for b in tcb):
                    bordered += 1
            if cells and bordered * 2 >= len(cells):
                inner = True
        if inner:
            return BORDER_CELL
        if outer:
            return BORDER_TABLE
        return BORDER_NONE

    # ------------------------------------------------------------------ notes
    def _notes_section(self) -> List[Block]:
        if not self.notes:
            return []
        blocks: List[Block] = []
        style = self.doc.default_style
        small = style.with_(size=max(8, style.size - 2))
        blocks.append(Paragraph(inlines=[TextRun("_" * 30, small)], mark_style=small, space_above=12.0))
        roots: Dict[str, Optional[etree._Element]] = {}
        for kind, note_id, label in self.notes:
            part = self.note_parts.get(kind)
            if part not in roots:
                roots[part] = self.pkg.xml(part) if part else None
            root = roots[part]
            if root is None:
                continue
            for note in root.findall(w(kind)):
                if note.get(w("id")) == note_id:
                    ctx = _Ctx(part=part, note_label=label)
                    blocks.extend(self._blocks(list(note), ctx))
                    break
        self.doc.warn("Dipnotlar/son notlar belgenin sonuna eklendi.")
        return blocks


def read_docx(data: bytes) -> Document:
    return DocxReader(data).read()
