"""Format-agnostic document model that sits between the DOCX reader and the UDF writer.

All lengths are in typographic points (1/72 inch), which is the unit UYAP's
Swing based editor uses for indents, spacing, margins and image sizes.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import List, Optional, Union

# Swing StyleConstants alignment values, as written by the UYAP editor.
ALIGN_LEFT = 0
ALIGN_CENTER = 1
ALIGN_RIGHT = 2
ALIGN_JUSTIFIED = 3

# javax.swing.text.TabStop alignment / leader values (TabSet="pos:align:leader").
TAB_ALIGN_LEFT = 0
TAB_ALIGN_RIGHT = 1
TAB_ALIGN_CENTER = 2
TAB_ALIGN_DECIMAL = 4
TAB_ALIGN_BAR = 5

TAB_LEAD_NONE = 0
TAB_LEAD_DOTS = 1
TAB_LEAD_HYPHENS = 2
TAB_LEAD_UNDERLINE = 3
TAB_LEAD_THICKLINE = 4
TAB_LEAD_EQUALS = 5

# Table border modes offered by the UYAP editor (Kutu / Kılavuz / Tümü / Yok).
BORDER_TABLE = "borderTable"
BORDER_ROW = "borderRow"
BORDER_CELL = "borderCell"
BORDER_NONE = "borderNone"


@dataclass(frozen=True)
class RunStyle:
    family: str = "Times New Roman"
    size: int = 12
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    superscript: bool = False
    subscript: bool = False
    color: Optional[int] = None  # signed 32-bit ARGB (java.awt.Color#getRGB)
    background: Optional[int] = None

    def with_(self, **kw) -> "RunStyle":
        return replace(self, **kw)


@dataclass
class TextRun:
    text: str
    style: RunStyle


@dataclass
class ImageRun:
    data: bytes  # PNG or JPEG bytes (both are read by javax.imageio)
    width: float  # display size in points
    height: float
    style: RunStyle = field(default_factory=RunStyle)


Inline = Union[TextRun, ImageRun]


@dataclass(frozen=True)
class TabStop:
    position: float  # points, relative to the paragraph's left indent
    align: int = TAB_ALIGN_LEFT
    leader: int = TAB_LEAD_NONE


@dataclass
class Paragraph:
    inlines: List[Inline] = field(default_factory=list)
    mark_style: RunStyle = field(default_factory=RunStyle)  # style of the paragraph's "\n"
    alignment: int = ALIGN_LEFT
    left_indent: float = 0.0
    right_indent: float = 0.0
    first_line_indent: float = 0.0
    hanging: float = 0.0
    space_above: float = 0.0
    space_below: float = 0.0
    line_spacing: float = 0.0  # extra space as a fraction of the line height (Swing semantics)
    tabs: List[TabStop] = field(default_factory=list)

    def plain_text(self) -> str:
        return "".join(i.text for i in self.inlines if isinstance(i, TextRun))


@dataclass
class Cell:
    paragraphs: List[Paragraph] = field(default_factory=list)
    background: Optional[int] = None


@dataclass
class Row:
    cells: List[Cell] = field(default_factory=list)


@dataclass
class Table:
    column_widths: List[float]
    rows: List[Row] = field(default_factory=list)
    border: str = BORDER_CELL


@dataclass
class PageBreak:
    style: RunStyle = field(default_factory=RunStyle)


Block = Union[Paragraph, Table, PageBreak]


# Indices of javax.print MediaSizeName values in the UYAP editor's media table.
MEDIA_A4 = 1
MEDIA_A5 = 2
MEDIA_LETTER = 3
MEDIA_JIS_B5 = 4
MEDIA_LEGAL = 5
MEDIA_EXECUTIVE = 6

# (width, height) in points, portrait.
MEDIA_SIZES = {
    MEDIA_A4: (595.2756, 841.8898),
    MEDIA_A5: (419.5276, 595.2756),
    MEDIA_LETTER: (612.0, 792.0),
    MEDIA_JIS_B5: (515.9055, 728.5039),
    MEDIA_LEGAL: (612.0, 1008.0),
    MEDIA_EXECUTIVE: (522.0, 756.0),
}


@dataclass
class PageSetup:
    media: int = MEDIA_A4
    landscape: bool = False
    # Margins of the page as the reader sees it (already oriented).
    left: float = 70.875
    right: float = 70.875
    top: float = 70.875
    bottom: float = 70.875
    header_offset: float = 20.0
    footer_offset: float = 20.0

    @property
    def text_width(self) -> float:
        w, h = MEDIA_SIZES.get(self.media, MEDIA_SIZES[MEDIA_A4])
        page_w = h if self.landscape else w
        return max(72.0, page_w - self.left - self.right)

    @property
    def text_height(self) -> float:
        w, h = MEDIA_SIZES.get(self.media, MEDIA_SIZES[MEDIA_A4])
        page_h = w if self.landscape else h
        return max(72.0, page_h - self.top - self.bottom)


@dataclass
class Document:
    page: PageSetup = field(default_factory=PageSetup)
    body: List[Block] = field(default_factory=list)
    header: List[Paragraph] = field(default_factory=list)
    footer: List[Paragraph] = field(default_factory=list)
    header_start_page: int = 1
    footer_page_numbers: bool = False
    default_style: RunStyle = field(default_factory=RunStyle)
    warnings: List[str] = field(default_factory=list)

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)
