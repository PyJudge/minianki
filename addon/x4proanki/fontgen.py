"""Card font for the reader: a .cpfont family holding exactly the characters of
the exported cards, drawn by Qt.

Qt picks a system font for every character it is asked to draw (Hangul, kana,
Han, IPA, Greek, math symbols, ...), so the X3, whose built-in font has none
of these, shows every card in one consistent face. Format: CrossPoint's
.cpfont v4 (firmware/lib/EpdFont/scripts/fontconvert_sdcard.py), 2-bit
greyscale, styles regular/bold/italic/bolditalic, no kerning or ligatures.
"""

from __future__ import annotations

import math
import os
import re
import struct
from dataclasses import dataclass

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QImage, QPainter, QRawFont

FAMILY = "X3Anki"
SIZES = (8, 10, 12, 14, 16, 18, 20, 22, 24)  # 8/10/12 also serve as the UI fallback
DPI = 150  # fontconvert_sdcard.py renders at 150 DPI
CPFONT_VERSION = 4
GLYPH_FMT = "<BBHhhH2xI"
TOC_FMT = "<B3xIIBhhHHBBBII"
GAP_FILL = 96  # unused code points up to this gap share an interval (RAM holds intervals, SD holds glyphs)
STYLES = ((False, False), (True, False), (False, True), (True, True))  # (bold, italic)

_LUT = bytes(3 if v >= 192 else 2 if v >= 128 else 1 if v >= 64 else 0 for v in range(256))
_APP = None  # kept alive: Qt font access needs an application object


def ensure_app() -> None:
    """Command line use has no Anki window; the native platform gives the system fonts."""
    global _APP
    if QGuiApplication.instance() is None:
        _APP = QGuiApplication([])


def intervals_for(codepoints: set[int]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for cp in sorted(set(codepoints) | set(range(0x20, 0x7F))):
        if out and cp - out[-1][1] <= GAP_FILL:
            out[-1][1] = cp
        else:
            out.append([cp, cp])
    return [(a, b) for a, b in out]


def _fp4(adv: float) -> int:
    return max(0, min(0xFFFF, round(adv * 16)))


class _Style:
    def __init__(self, family: str, px: int, bold: bool, italic: bool):
        self.font = QFont(family)
        self.font.setPixelSize(px)
        self.font.setBold(bold)
        self.font.setItalic(italic)
        self.font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        self.fm = QFontMetricsF(self.font)
        self.px = px

    def glyph(self, cp: int) -> tuple[tuple, bytes]:
        ch = chr(cp)
        adv = self.fm.horizontalAdvance(ch)
        w = h = self.px * 3
        img = QImage(w, h, QImage.Format.Format_Grayscale8)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setFont(self.font)
        p.setPen(Qt.GlobalColor.white)
        ox, oy = self.px, self.px * 2
        p.drawText(QPointF(ox, oy), ch)
        p.end()
        bpl = img.bytesPerLine()
        raw = bytes(img.constBits().asarray(bpl * h))
        rows = [raw[y * bpl:y * bpl + w].translate(_LUT) for y in range(h)]
        ys = [y for y in range(h) if any(rows[y])]
        if not ys:
            return (0, 0, _fp4(adv), 0, 0), b""
        y0, y1 = ys[0], ys[-1]
        inked = [rows[y] for y in ys]
        x0 = min(len(r) - len(r.lstrip(b"\0")) for r in inked)
        x1 = max(len(r.rstrip(b"\0")) for r in inked) - 1
        gw, gh = x1 - x0 + 1, y1 - y0 + 1
        if gw > 255 or gh > 255:
            return (0, 0, _fp4(adv), 0, 0), b""
        vals = b"".join(rows[y][x0:x1 + 1] for y in range(y0, y1 + 1))
        packed = bytearray()
        for i in range(0, len(vals), 4):
            q = vals[i:i + 4].ljust(4, b"\0")
            packed.append(q[0] << 6 | q[1] << 4 | q[2] << 2 | q[3])
        return (gw, gh, _fp4(adv), x0 - ox, oy - y0), bytes(packed)


def _style_section(st: _Style, intervals, used: set[int]) -> tuple[bytes, tuple[int, int, int, int, int]]:
    """One style's intervals, glyphs and bitmaps, and its TOC values
    (intervals, glyphs, advanceY, ascender, descender)."""
    iv_data, glyphs, bitmaps = bytearray(), bytearray(), bytearray()
    idx = 0
    for a, b in intervals:
        iv_data += struct.pack("<III", a, b, idx)
        idx += b - a + 1
        for cp in range(a, b + 1):
            if cp not in used:  # gap filler: an empty glyph costs 16 bytes on SD, no RAM
                glyphs += struct.pack(GLYPH_FMT, 0, 0, 0, 0, 0, 0, len(bitmaps))
                continue
            (gw, gh, adv, left, top), bits = st.glyph(cp)
            glyphs += struct.pack(GLYPH_FMT, gw, gh, adv, left, top, len(bits), len(bitmaps))
            bitmaps += bits
    toc = (len(intervals), idx, min(255, math.ceil(st.fm.lineSpacing())), math.ceil(st.fm.ascent()),
           -math.ceil(st.fm.descent()))
    return bytes(iv_data + glyphs + bitmaps), toc


GENERIC_FAMILIES = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "ui-sans-serif",
                    "ui-serif", "ui-monospace", "-apple-system", "inherit", "initial"}


def css_families(css: str) -> list[str]:
    """font-family list of the note type's `.card { }` rule, in order."""
    out: list[str] = []
    for m in re.finditer(r"\.card\s*\{([^}]*)\}", css):
        ff = re.search(r"font-family\s*:\s*([^;}]+)", m.group(1))
        if ff:
            out = [p.strip().strip("'\"").strip() for p in ff.group(1).split(",") if p.strip()]
    return out


def installed_family(candidates: list[str]) -> str | None:
    """First of `candidates` installed on this computer (case-insensitive), skipping generic names."""
    ensure_app()
    known = {f.lower(): f for f in QFontDatabase.families()}
    return next((known[c.lower()] for c in candidates if c.lower() not in GENERIC_FAMILIES and c.lower() in known),
                None)


def default_family() -> str:
    """The system's default UI font (used when no note type names an installed font)."""
    ensure_app()
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()


class FontFileError(Exception):
    pass


def family_from_file(path: str) -> str:
    """Loads a .ttf/.otf/.ttc for this run and returns its (first) family name."""
    if not os.path.isfile(path):
        raise FontFileError(f"Card font file not found: {path}")
    fid = QFontDatabase.addApplicationFont(path)
    families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
    if not families:
        raise FontFileError(f"Not a usable font file: {path}")
    return families[0]


@dataclass
class FontReport:
    family: str
    bytes: int
    # characters the chosen font lacks; Qt draws them with other installed fonts
    borrowed: int


def write_family(codepoints: set[int], out_root: str, sizes=SIZES, family: str | None = None,
                 font_file: str | None = None, progress=None) -> FontReport:
    """Writes /.fonts/X3Anki/X3Anki_<size>.cpfont under out_root.

    The glyphs come from `font_file` when given, else from `family`, else from
    the system's default UI font."""
    ensure_app()
    if font_file:
        family = family_from_file(font_file)
    family = family or default_family()
    used = {cp for cp in codepoints if cp >= 0x20 and not 0xD800 <= cp <= 0xDFFF} | set(range(0x20, 0x7F))
    raw = QRawFont.fromFont(_Style(family, 32, False, False).font)  # the font itself, no fallback
    borrowed = sum(1 for cp in used if cp > 0x20 and not raw.supportsCharacter(cp))
    intervals = intervals_for(used)
    out_dir = os.path.join(out_root, ".fonts", FAMILY)
    os.makedirs(out_dir, exist_ok=True)
    total = 0
    for n, size in enumerate(sizes):
        if progress:
            progress(f"Drawing the card font... size {n + 1}/{len(sizes)}")
        px = round(size * DPI / 72)
        sections = [_style_section(_Style(family, px, bold, italic), intervals, used) for bold, italic in STYLES]
        header = struct.pack("<8sHHB19s", b"CPFONT\x00\x00", CPFONT_VERSION, 1, len(sections), bytes(19))
        offset = len(header) + 32 * len(sections)
        toc = bytearray()
        for sid, (data, (n_iv, n_glyphs, advance_y, ascender, descender)) in enumerate(sections):
            toc += struct.pack(TOC_FMT, sid, n_iv, n_glyphs, advance_y, ascender, descender, 0, 0, 0, 0, 0, offset, 0)
            offset += len(data)
        path = os.path.join(out_dir, f"{FAMILY}_{size}.cpfont")
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(header + toc + b"".join(data for data, _ in sections))
        os.replace(tmp, path)
        total += os.path.getsize(path)
    return FontReport(family, total, borrowed)
