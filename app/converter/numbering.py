"""Word list numbering: definitions, counters and label rendering.

Labels are rendered to literal text exactly as Word displays them ("1.2.",
"a)", "IV-", bullets), which keeps the numbering identical in UYAP regardless
of how its own list engine would count.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from lxml import etree

from .ooxml import WVAL, w

# Private-use code points used by Symbol / Wingdings bullets → Unicode.
SYMBOL_FONT_MAP = {
    "symbol": {0xB7: "•", 0xA7: "♣", 0xA8: "♦", 0xA9: "♥", 0xAA: "♠", 0x2D: "−", 0xD8: "¬", 0xDE: "⇒", 0xAE: "→", 0xE0: "◊"},
    "wingdings": {
        0x6C: "●", 0x6E: "■", 0x6F: "□", 0x71: "❑", 0x72: "❒", 0x75: "◆", 0x76: "❖", 0x77: "⬥",
        0x9F: "•", 0xA1: "○", 0xA7: "▪", 0xA8: "◻", 0xD8: "➢", 0xE0: "➝", 0xE8: "➔", 0xF0: "⇨",
        0xFB: "✗", 0xFC: "✓", 0xFD: "☒", 0xFE: "☑", 0x4A: "☺", 0x4C: "☹", 0x43: "👍", 0x46: "☞",
    },
    "wingdings 2": {0x97: "•", 0x98: "▪", 0xA2: "○", 0x50: "✓", 0x4F: "✗", 0x52: "☑", 0x54: "☒"},
    "wingdings 3": {0x7D: "▶", 0x75: "▶", 0x84: "►", 0xC4: "➤", 0x22: "▸"},
    "webdings": {0x3D: "■", 0x3C: "□", 0x6E: "●"},
}


def map_symbol_char(ch: str, font: Optional[str]) -> str:
    """Translate symbol-font characters (often in U+F0xx) to real Unicode."""
    if not ch:
        return ch
    cp = ord(ch[0])
    pua = 0xF000 <= cp <= 0xF0FF
    if pua:
        cp -= 0xF000
    table = SYMBOL_FONT_MAP.get((font or "").lower())
    if table is None:
        if not pua:
            return ch
        table = SYMBOL_FONT_MAP["symbol"]
    return table.get(cp, "•")


def to_roman(n: int) -> str:
    if n <= 0:
        return str(n)
    vals = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
            (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out = []
    for v, s in vals:
        while n >= v:
            out.append(s)
            n -= v
    return "".join(out)


def to_letters(n: int) -> str:
    # Word: a..z, aa..zz, aaa.. (repeated letter, not base-26)
    if n <= 0:
        return str(n)
    letter = chr(ord("A") + (n - 1) % 26)
    return letter * ((n - 1) // 26 + 1)


_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def format_number(n: int, fmt: str) -> str:
    if fmt in ("decimal", "", None, "ordinal", "cardinalText", "ordinalText", "decimalHalfWidth", "decimalFullWidth"):
        return str(n)
    if fmt == "decimalZero":
        return f"{n:02d}"
    if fmt == "upperRoman":
        return to_roman(n)
    if fmt == "lowerRoman":
        return to_roman(n).lower()
    if fmt == "upperLetter":
        return to_letters(n)
    if fmt == "lowerLetter":
        return to_letters(n).lower()
    if fmt == "decimalEnclosedCircle" and 1 <= n <= 20:
        return _CIRCLED[n - 1]
    if fmt == "decimalEnclosedParen":
        return f"({n})"
    if fmt == "none":
        return ""
    return str(n)


@dataclass
class Level:
    fmt: str = "decimal"
    text: str = "%1."
    start: int = 1
    restart: Optional[int] = None  # w:lvlRestart (1-based level number), 0 = never
    is_legal: bool = False
    suffix: str = "tab"
    ppr: Optional[etree._Element] = None
    rpr: Optional[etree._Element] = None
    bullet_font: Optional[str] = None


@dataclass
class AbstractNum:
    levels: Dict[int, Level] = field(default_factory=dict)
    num_style_link: Optional[str] = None
    style_link: Optional[str] = None


@dataclass
class Num:
    abstract_id: str
    overrides: Dict[int, Level] = field(default_factory=dict)
    start_overrides: Dict[int, int] = field(default_factory=dict)


def _int(el: Optional[etree._Element], default: Optional[int] = None) -> Optional[int]:
    if el is None:
        return default
    try:
        return int(el.get(WVAL))
    except (TypeError, ValueError):
        return default


def _parse_level(lvl: etree._Element) -> Level:
    lv = Level()
    fmt = lvl.find(w("numFmt"))
    if fmt is not None:
        lv.fmt = fmt.get(WVAL, "decimal")
    txt = lvl.find(w("lvlText"))
    if txt is not None:
        lv.text = txt.get(WVAL, "")
    lv.start = _int(lvl.find(w("start")), 1 if lv.fmt != "decimalZero" else 1)
    lv.restart = _int(lvl.find(w("lvlRestart")))
    lv.is_legal = lvl.find(w("isLgl")) is not None and lvl.find(w("isLgl")).get(WVAL, "1") not in ("0", "false")
    suff = lvl.find(w("suff"))
    if suff is not None:
        lv.suffix = suff.get(WVAL, "tab")
    lv.ppr = lvl.find(w("pPr"))
    lv.rpr = lvl.find(w("rPr"))
    if lv.rpr is not None:
        fonts = lv.rpr.find(w("rFonts"))
        if fonts is not None:
            lv.bullet_font = fonts.get(w("ascii")) or fonts.get(w("hAnsi"))
    return lv


class Numbering:
    def __init__(self, root: Optional[etree._Element]):
        self.abstracts: Dict[str, AbstractNum] = {}
        self.nums: Dict[str, Num] = {}
        if root is None:
            return
        for an in root.iter(w("abstractNum")):
            a = AbstractNum()
            for lvl in an.findall(w("lvl")):
                a.levels[int(lvl.get(w("ilvl"), "0"))] = _parse_level(lvl)
            link = an.find(w("numStyleLink"))
            a.num_style_link = link.get(WVAL) if link is not None else None
            link = an.find(w("styleLink"))
            a.style_link = link.get(WVAL) if link is not None else None
            self.abstracts[an.get(w("abstractNumId"))] = a
        for num in root.iter(w("num")):
            ref = num.find(w("abstractNumId"))
            if ref is None:
                continue
            n = Num(abstract_id=ref.get(WVAL))
            for ov in num.findall(w("lvlOverride")):
                ilvl = int(ov.get(w("ilvl"), "0"))
                so = ov.find(w("startOverride"))
                if so is not None:
                    n.start_overrides[ilvl] = _int(so, 1)
                lvl = ov.find(w("lvl"))
                if lvl is not None:
                    n.overrides[ilvl] = _parse_level(lvl)
            self.nums[num.get(w("numId"))] = n
        # counters: key -> list of current values (None = not started)
        self._counters: Dict[str, List[Optional[int]]] = {}
        self._style_num_ids: Dict[str, str] = {}

    def resolve_abstract(self, abstract_id: str, styles_num_lookup=None, depth: int = 0) -> Optional[AbstractNum]:
        a = self.abstracts.get(abstract_id)
        if a is None:
            return None
        if a.num_style_link and not a.levels and styles_num_lookup and depth < 5:
            linked_num_id = styles_num_lookup(a.num_style_link)
            linked = self.nums.get(linked_num_id) if linked_num_id else None
            if linked:
                return self.resolve_abstract(linked.abstract_id, styles_num_lookup, depth + 1)
        return a

    def level(self, num_id: str, ilvl: int, styles_num_lookup=None) -> Optional[Level]:
        num = self.nums.get(num_id)
        if num is None:
            return None
        if ilvl in num.overrides:
            return num.overrides[ilvl]
        a = self.resolve_abstract(num.abstract_id, styles_num_lookup)
        if a is None:
            return None
        return a.levels.get(ilvl)

    def next_label(self, num_id: str, ilvl: int, styles_num_lookup=None) -> Optional[Tuple[str, Level]]:
        """Advance the counter for (num_id, ilvl) and return (label text, level)."""
        num = self.nums.get(num_id)
        if num is None:
            return None
        a = self.resolve_abstract(num.abstract_id, styles_num_lookup)
        if a is None:
            return None

        def lvl_of(i: int) -> Level:
            return num.overrides.get(i) or a.levels.get(i) or Level(text="", fmt="none")

        def start_of(i: int) -> int:
            return num.start_overrides.get(i, lvl_of(i).start)

        # Word shares counters between w:num instances of the same abstractNum
        # unless the instance restarts numbering through a startOverride.
        key = f"num:{num_id}" if num.start_overrides else f"abs:{num.abstract_id}"
        counters = self._counters.setdefault(key, [None] * 9)
        ilvl = max(0, min(8, ilvl))

        counters[ilvl] = start_of(ilvl) if counters[ilvl] is None else counters[ilvl] + 1
        for deeper in range(ilvl + 1, 9):
            restart = lvl_of(deeper).restart
            # Default: restart after any shallower level; lvlRestart=N restarts after level N-1.
            if restart is None or (restart != 0 and ilvl < restart):
                counters[deeper] = None

        level = lvl_of(ilvl)
        if level.fmt == "bullet":
            text = level.text
            label = "".join(map_symbol_char(ch, level.bullet_font) for ch in text) if text else ""
            return label, level

        def repl(m: "re.Match[str]") -> str:
            i = int(m.group(1)) - 1
            if not 0 <= i <= 8:
                return ""
            value = counters[i] if counters[i] is not None else start_of(i)
            fmt = lvl_of(i).fmt
            if level.is_legal and fmt not in ("decimalZero",):
                fmt = "decimal"
            return format_number(value, fmt)

        label = re.sub(r"%(\d)", repl, level.text or "")
        return label, level
