"""Card HTML -> small, well-formed XHTML the reader lays out like a book page.

Kept: text structure (paragraphs, line breaks, lists, tables, ruby, headings),
bold/italic/underline/strike, sup/sub, alignment, relative font sizes, images.
A fill-in blank drawn as an empty box with a line under it (`min-width` +
`border-bottom`) becomes underscores as wide; a line under text becomes underline.
Dropped: sound, video, replay buttons, scripts, colors, backgrounds, font
families, links, inputs, classes. MathJax becomes Unicode text with sup/sub.
"""

from __future__ import annotations

import html as htmlmod
import re
from html.parser import HTMLParser

from .mathtext import latex_to_html

_RE_AV = re.compile(r"\[(?:anki:play:[qa]:\d+|sound:[^\]]*)\]")
_RE_MATH = re.compile(r"\\\((.+?)\\\)|\\\[(.+?)\\\]", re.S)

ALLOWED = {
    "b", "strong", "i", "em", "u", "s", "strike", "del", "sup", "sub", "br", "hr", "p", "div", "span",
    "ul", "ol", "li", "table", "thead", "tbody", "tr", "td", "th", "ruby", "rt", "h1", "h2", "h3", "h4",
    "h5", "h6", "blockquote", "pre", "code", "img",
}
RENAME = {"strong": "b", "em": "i", "center": "div", "font": "span", "big": "span", "small": "span",
          # block elements the reader lacks keep their own line
          **dict.fromkeys(("details", "summary", "section", "article", "header", "footer", "main", "aside",
                           "nav", "figure", "figcaption", "dl", "dt", "dd", "address"), "div")}
VOID = {"br", "hr", "img", "area", "base", "col", "embed", "input", "link", "meta", "param", "source",
        "track", "wbr", "keygen"}
# Characters XML 1.0 forbids; the reader's parser rejects the whole side on one.
_RE_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")
# Dropped with everything inside.
DROP = {"script", "style", "audio", "video", "object", "iframe", "head", "title", "button", "input",
        "select", "textarea", "svg", "math", "canvas", "noscript", "rp", "template"}
STYLE_KEEP = {"text-align", "font-weight", "font-style", "text-decoration", "vertical-align", "font-size"}
FONT_SIZE_KEYWORDS = {"xx-small": 60, "x-small": 75, "small": 89, "medium": 100, "large": 120, "x-large": 150,
                      "xx-large": 200, "smaller": 83, "larger": 120}
FONT_TAG_SIZES = {"1": 63, "2": 82, "3": 100, "4": 113, "5": 150, "6": 200, "7": 300}
_ALIGNS = ("left", "right", "center", "justify")


def _font_size_percent(value: str, base_px: float) -> int | None:
    v = value.strip().lower()
    if v in FONT_SIZE_KEYWORDS:
        return FONT_SIZE_KEYWORDS[v]
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)\s*(px|pt|em|rem|%)?", v)
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2) or "px"
    pct = {"px": n / base_px * 100, "pt": n * 4 / 3 / base_px * 100, "em": n * 100, "rem": n * 100, "%": n}[unit]
    return max(10, min(400, round(pct)))


def _clean_style(style: str, base_px: float, extra: dict | None = None) -> str:
    out: dict[str, str] = {}
    for decl in style.split(";"):
        if ":" not in decl:
            continue
        k, v = decl.split(":", 1)
        k, v = k.strip().lower(), v.strip().replace("!important", "").strip()
        if k == "border-bottom" and _visible_border(v):
            k, v = "text-decoration", "underline"  # a blank's line under the text (Anki draws a border)
        if k == "min-width":
            em = _em(v, base_px)
            if em:
                out[k] = f"{em:g}em"  # taken out again by _Converter: an empty blank's width
            continue
        if k not in STYLE_KEEP or not v:
            continue
        if k == "text-align":
            v = {"start": "left", "end": "right", "-webkit-center": "center", "-moz-center": "center"}.get(v.lower(), v.lower())
            if v not in _ALIGNS:
                continue
        if k == "font-weight":
            # The reader draws regular or bold only; semi-bold (600) reads as bold.
            w = v.lower()
            v = "bold" if w in ("bold", "bolder") or (w.isdigit() and int(w) >= 600) else "normal"
        if k == "font-size":
            pct = _font_size_percent(v, base_px)
            if pct is None or pct == 100:
                continue
            v = f"{pct}%"
        out[k] = v
    for k, v in (extra or {}).items():
        out.setdefault(k, v)  # the element's own style wins
    return "; ".join(f"{k}: {v}" for k, v in out.items())


def _visible_border(v: str) -> bool:
    """A `border-bottom` value that draws a line (not none/hidden, not 0 wide)."""
    words = v.lower().split()
    if not words or any(w in ("none", "hidden") for w in words):
        return False
    return not any(re.fullmatch(r"0(?:\.0*)?(?:px|em|pt)?", w) for w in words)


def _em(v: str, base_px: float) -> float | None:
    m = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)\s*(px|em|rem|pt)\s*", v.lower())
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2)
    em = n / base_px if unit == "px" else n * 4 / 3 / base_px if unit == "pt" else n
    return round(em, 2) or None


_RE_AT_BLOCK = re.compile(r"@(?:media|supports)[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", re.S)
_RE_COMMENT = re.compile(r"/\*.*?\*/", re.S)


def class_styles(css: str, base_px: float) -> dict[str, dict[str, str]]:
    """Kept properties (alignment, size, bold, italic, ...) of simple class rules
    (`.name { }`, `div.name { }`) in the note CSS. Dark-mode and other @media
    rules are left out; later rules override earlier ones, as in CSS."""
    css = _RE_AT_BLOCK.sub("", _RE_COMMENT.sub("", css))
    out: dict[str, dict[str, str]] = {}
    for m in re.finditer(r"([^{}]+)\{([^}]*)\}", css):
        decl = _clean_style(m.group(2), base_px)
        if not decl:
            continue
        props = dict(p.split(": ", 1) for p in decl.split("; "))
        for sel in m.group(1).split(","):
            cm = re.fullmatch(r"(?:\w+)?\.([\w-]+)", sel.strip())
            if cm and cm.group(1) != "card":
                out.setdefault(cm.group(1), {}).update(props)
    return out


def _px(v: str | None) -> int | None:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(px)?\s*", v or "")
    return round(float(m.group(1))) or None if m else None


def _style_value(style: str, prop: str) -> str | None:
    m = re.search(r"(?:^|;)\s*" + prop + r"\s*:\s*([^;]+)", style, re.I)
    return m.group(1) if m else None


class _Converter(HTMLParser):
    def __init__(self, base_px: float, image_map, classes: dict[str, dict[str, str]] | None = None,
                 question: bool = False):
        super().__init__(convert_charrefs=True)
        self.question = question
        self.base_px = base_px
        self.image_map = image_map
        self.classes = classes or {}
        self.out: list[str] = []
        self.stack: list[str | None] = []  # None = unwrapped element
        # Open elements that may be a fill-in blank (a width and a line under it), by
        # stack depth: out length after the opening tag, width in em, the opening tag
        # without the line.
        self.blanks: dict[int, tuple[int, float, str]] = {}
        self.skip = 0

    def _open(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        a = {k.lower(): _RE_BAD_XML.sub("", v or "") for k, v in attrs if k}
        cls = a.get("class", "")
        # Hidden content stays hidden, as in Anki. No clicks on the reader: the
        # "show hint" link goes and a hint is shown open on the answer side only.
        hint = "hint" in cls.split()
        hidden = re.search(r"display\s*:\s*none", a.get("style", ""), re.I) is not None
        if ("replay-button" in cls or "soundLink" in cls or (hint and (tag == "a" or self.question))
                or (hidden and not hint)):
            if tag not in VOID and not self_closing:
                self.skip += 1
            return
        extra = {}
        if "cloze" in cls.split() and "cloze-inactive" not in cls:
            extra["font-weight"] = "bold"
        for c in cls.split():
            extra.update(self.classes.get(c, {}))
        if a.get("align", "").strip().lower() in _ALIGNS:
            extra["text-align"] = a["align"].strip().lower()
        if tag == "center":
            extra["text-align"] = "center"
        if tag == "pre":
            extra["text-align"] = "left"
        if tag == "font" and a.get("size", "").strip() in FONT_TAG_SIZES:
            extra["font-size"] = f"{FONT_TAG_SIZES[a['size'].strip()]}%"
        if tag in ("big", "small"):
            extra["font-size"] = "120%" if tag == "big" else "83%"
        name = RENAME.get(tag, tag)
        if name == "img":
            # Width/height the card asks for (attribute or inline px), as Anki shows it.
            w, h = _px(a.get("width")), _px(a.get("height"))
            st = a.get("style", "")
            w = w or _px(_style_value(st, "width"))
            h = h or _px(_style_value(st, "height"))
            src = self.image_map(a.get("src", ""), w, h)
            if src:
                self.out.append(f'<img src="{htmlmod.escape(src, quote=True)}"/>')
            return
        if name not in ALLOWED:
            if not self_closing and tag not in VOID:
                self.stack.append(None)
            return
        style = _clean_style(a.get("style", ""), self.base_px, extra)
        decls = [d for d in style.split("; ") if d and not d.startswith("min-width: ")]
        widths = [d for d in style.split("; ") if d.startswith("min-width: ")]
        attr = f' style="{htmlmod.escape("; ".join(decls), quote=True)}"' if decls else ""
        plain = [d for d in decls if d != "text-decoration: underline"]
        blank = bool(widths) and len(plain) < len(decls)  # a width and a line under it
        plain_attr = f' style="{htmlmod.escape("; ".join(plain), quote=True)}"' if plain else ""
        for k in ("colspan", "rowspan"):
            if name in ("td", "th") and a.get(k, "").isdigit():
                attr += f' {k}="{a[k]}"'
        if name in VOID or self_closing:
            self.out.append(f"<{name}{attr}/>")
        else:
            self.out.append(f"<{name}{attr}>")
            self.stack.append(name)
            if blank:
                self.blanks[len(self.stack)] = (len(self.out), float(widths[-1][11:-2]), f"<{name}{plain_attr}>")

    def handle_starttag(self, tag, attrs):
        if self.skip or tag in DROP:
            if tag not in VOID:
                self.skip += 1
            return
        self._open(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        if self.skip or tag in DROP:
            return
        self._open(tag, attrs, True)

    def handle_endtag(self, tag):
        if self.skip:
            if tag not in VOID:
                self.skip -= 1
            return
        if tag in VOID:
            return
        # Close up to the matching open element; unknown closers are ignored.
        name = RENAME.get(tag, tag)
        if name not in self.stack and None not in self.stack:
            return
        while self.stack:
            depth = len(self.stack)
            t = self.stack.pop()
            if depth in self.blanks:
                self._fill_blank(*self.blanks.pop(depth))
            if t is not None:
                self.out.append(f"</{t}>")
                if t == name:
                    break
            elif name not in ALLOWED:
                break

    def handle_data(self, data):
        if not self.skip:
            text = htmlmod.escape(_RE_BAD_XML.sub("", data), quote=False)
            if "pre" in self.stack:  # the reader collapses spaces: keep code indentation
                text = text.replace(" ", "\u00a0").replace("\r\n", "\n").replace("\n", "<br/>")
            self.out.append(text)

    def _fill_blank(self, after: int, em: float, plain_tag: str) -> None:
        """A blank Anki draws as an empty box with a line under it (`min-width` +
        `border-bottom`): the reader has no boxes, so it gets underscores as wide.
        The line under them would double the underscores: an empty blank drops it."""
        inner = re.sub(r"<[^>]*>", "", "".join(self.out[after:]))
        if inner.replace("&nbsp;", "").replace("\u00a0", "").strip():
            return  # text in it: shown as it is (underlined when the box has a line)
        self.out[after - 1] = plain_tag
        del self.out[after:]
        self.out.append("_" * max(2, round(em * 2)))

    def result(self) -> str:
        self.close()
        return "".join(self.out) + "".join(f"</{t}>" for t in reversed(self.stack) if t)


def _math(html: str) -> str:
    def sub(m: re.Match) -> str:
        inline, display = m.group(1), m.group(2)
        tex = htmlmod.unescape(re.sub(r"<br\s*/?>", " ", inline if inline is not None else display))
        tex = re.sub(r"<[^>]+>", "", tex)
        out = latex_to_html(tex)
        return f'<div style="text-align: center">{out}</div>' if display is not None else out
    return _RE_MATH.sub(sub, html)


def card_css_base(css: str) -> tuple[float, str | None]:
    """(base font px, text-align) from the note type's `.card { }` rule."""
    base, align = 20.0, None
    for m in re.finditer(r"\.card\s*\{([^}]*)\}", css):
        body = m.group(1)
        fs = re.search(r"font-size\s*:\s*(\d+(?:\.\d*)?|\.\d+)\s*(px|pt)?", body)
        if fs:
            base = float(fs.group(1)) * (4 / 3 if fs.group(2) == "pt" else 1)
        ta = re.search(r"text-align\s*:\s*([\w-]+)", body)
        if ta:
            align = {"start": "left", "end": "right", "-webkit-center": "center"}.get(ta.group(1).lower(),
                                                                                    ta.group(1).lower())
    return base, align


MAX_SIDE_BYTES = 46 * 1024  # the reader refuses sides over 48 KB (AnkiStore.cpp)


def convert_side(html: str, css: str, image_map, question: bool = False) -> str:
    """Anki-rendered side + note type CSS -> reader XHTML (cut to fit if huge)."""
    out = _convert(html, css, image_map, question)
    while len(out.encode()) > MAX_SIDE_BYTES and len(html) > 100:
        html = html[: len(html) * 3 // 4]
        out = _convert(html + " […]", css, image_map, question)
    return out


def _convert(html: str, css: str, image_map, question: bool = False) -> str:
    base_px, align = card_css_base(css)
    html = _math(_RE_AV.sub("", html))
    conv = _Converter(base_px, image_map, class_styles(css, base_px), question)
    conv.feed(html)
    body = re.sub(r"(<br/>\s*){3,}", "<br/><br/>", conv.result()).strip()
    # Unset alignment would fall back to justified text; Anki shows it left-aligned.
    return f'<div style="text-align: {align if align in ("center", "right", "justify") else "left"}">{body}</div>'
