"""MathJax LaTeX -> Unicode text with <sup>/<sub>, for a reader without a TeX engine.

Covers what flashcards usually hold: Greek, operators, relations, arrows,
fractions, roots, sub/superscripts, accents, \\text, \\mathbb, environments.
Unknown commands keep their name so nothing silently disappears.
"""

from __future__ import annotations

import html as htmlmod
import re

SYMBOLS = {
    # Greek
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ϵ", "varepsilon": "ε", "zeta": "ζ",
    "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν",
    "xi": "ξ", "pi": "π", "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ",
    "upsilon": "υ", "phi": "ϕ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ",
    "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    # operators
    "times": "×", "div": "÷", "cdot": "·", "pm": "±", "mp": "∓", "ast": "∗", "star": "⋆", "circ": "∘",
    "bullet": "•", "oplus": "⊕", "otimes": "⊗", "sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫",
    "iint": "∬", "iiint": "∭", "oint": "∮", "partial": "∂", "nabla": "∇", "infty": "∞", "sqrt": "√",
    "cup": "∪", "cap": "∩", "bigcup": "⋃", "bigcap": "⋂", "wedge": "∧", "vee": "∨", "land": "∧", "lor": "∨",
    "neg": "¬", "lnot": "¬", "setminus": "∖", "angle": "∠", "triangle": "△", "perp": "⊥", "parallel": "∥",
    # relations
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈", "equiv": "≡",
    "sim": "∼", "simeq": "≃", "cong": "≅", "propto": "∝", "ll": "≪", "gg": "≫", "in": "∈", "notin": "∉",
    "ni": "∋", "subset": "⊂", "supset": "⊃", "subseteq": "⊆", "supseteq": "⊇", "mid": "∣", "models": "⊨",
    "vdash": "⊢", "doteq": "≐",
    # arrows
    "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←", "Rightarrow": "⇒", "Leftarrow": "⇐",
    "leftrightarrow": "↔", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⟹", "mapsto": "↦",
    "longrightarrow": "⟶", "longleftarrow": "⟵", "uparrow": "↑", "downarrow": "↓", "rightleftharpoons": "⇌",
    "nearrow": "↗", "searrow": "↘",
    # misc
    "forall": "∀", "exists": "∃", "nexists": "∄", "emptyset": "∅", "varnothing": "∅", "aleph": "ℵ",
    "hbar": "ℏ", "ell": "ℓ", "Re": "ℜ", "Im": "ℑ", "wp": "℘", "degree": "°", "prime": "′", "ldots": "…",
    "cdots": "⋯", "vdots": "⋮", "ddots": "⋱", "dots": "…", "therefore": "∴", "because": "∵", "top": "⊤",
    "bot": "⊥", "langle": "⟨", "rangle": "⟩", "lceil": "⌈", "rceil": "⌉", "lfloor": "⌊", "rfloor": "⌋",
    "lvert": "|", "rvert": "|", "vert": "|", "Vert": "‖", "|": "‖", "{": "{", "}": "}", "%": "%", "$": "$",
    "#": "#", "&": "&", "_": "_", "backslash": "\\", "checkmark": "✓",
    # spacing
    ",": " ", ";": " ", ":": " ", "!": "", " ": " ", "quad": " ", "qquad": "  ",
}
FUNCTIONS = {"sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
             "log", "ln", "lg", "exp", "lim", "max", "min", "sup", "inf", "det", "dim", "gcd", "deg", "arg", "ker",
             "Pr", "mod", "bmod", "liminf", "limsup"}
BLACKBOARD = {"R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ", "P": "ℙ", "H": "ℍ", "E": "𝔼"}
ACCENTS = {"vec": "⃗", "hat": "̂", "widehat": "̂", "bar": "̄", "overline": "̅",
           "tilde": "̃", "widetilde": "̃", "dot": "̇", "ddot": "̈", "underline": "̲"}
DROP_ARG = {"label", "tag", "hspace", "vspace", "color", "textcolor"}  # textcolor keeps its 2nd arg
PASS_ARG = {"text", "textrm", "mathrm", "mathit", "mathsf", "mathtt", "operatorname", "textit", "mbox",
            "displaystyle", "textstyle", "boxed", "mathcal", "mathfrak", "pmb", "boldsymbol", "mathbf",
            "textbf", "bm"}
BOLD = {"mathbf", "textbf", "boldsymbol", "bm", "pmb"}


class _Parser:
    def __init__(self, s: str):
        self.s = s
        self.i = 0

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def raw_group(self) -> str:
        """Next {..} argument as written (for \\ce, which has its own syntax)."""
        start = self.i
        self.group()
        body = self.s[start:self.i].strip()
        return body[1:-1] if body.startswith("{") and body.endswith("}") else body

    def group(self) -> str:
        """Next argument: {..} or a single token, converted."""
        while self.peek() == " ":
            self.i += 1
        if self.peek() == "{":
            depth, start = 0, self.i
            while self.i < len(self.s):
                c = self.s[self.i]
                if c == "\\":
                    self.i += 2
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        self.i += 1
                        return convert(self.s[start + 1:self.i - 1])
                self.i += 1
            return convert(self.s[start + 1:])
        if self.peek() == "\\":
            start = self.i
            self.i += 1
            while self.peek().isalpha():
                self.i += 1
            if self.i == start + 1:
                self.i += 1
            return convert(self.s[start:self.i])
        c = self.peek()
        self.i += 1
        return htmlmod.escape(c, quote=False)

    def optional(self) -> str | None:
        if self.peek() != "[":
            return None
        end = self.s.find("]", self.i)
        if end < 0:
            return None
        val = convert(self.s[self.i + 1:end])
        self.i = end + 1
        return val


_CE_ARROWS = {"<=>": "⇌", "<->": "↔", "->": "→", "<-": "←", "=": "="}


def chem(formula: str) -> str:
    """mhchem \\ce{..}: counts after elements go down, charges up, arrows become symbols."""
    out: list[str] = []
    for token in re.split(r"(<=>|<->|->|<-|\s+)", formula):
        if not token:
            continue
        arrow = _CE_ARROWS.get(token)
        if arrow:
            out.append(f" {arrow} ")
            continue
        if token.isspace():
            out.append(" ")
            continue
        t = re.sub(r"\^\{?([0-9]*[+-])\}?|\^\{?([^{}\s]+)\}?", lambda m: f"<sup>{m.group(1) or m.group(2)}</sup>", token)
        t = re.sub(r"_\{?([^{}\s]+)\}?", r"<sub>\1</sub>", t)
        t = re.sub(r"(?<=[A-Za-z)\]])(\d+)", r"<sub>\1</sub>", t)
        t = re.sub(r"(?<=[A-Za-z)\]])([+-])$", r"<sup>\1</sup>", t)
        out.append(t)
    return " ".join("".join(out).split())


def _plain(html: str) -> bool:
    return "<" not in html and len(html) <= 3


def convert(tex: str) -> str:
    p = _Parser(tex)
    out: list[str] = []
    while p.i < len(tex):
        c = tex[p.i]
        if c == "\\":
            p.i += 1
            start = p.i
            while p.peek().isalpha():
                p.i += 1
            name = tex[start:p.i]
            if not name:  # \, \{ \| etc.
                name = p.peek()
                p.i += 1
            if name in ("frac", "dfrac", "tfrac"):
                num, den = p.group(), p.group()
                if _plain(num) and _plain(den):
                    out.append(f"<sup>{num}</sup>⁄<sub>{den}</sub>")
                else:
                    wrap = lambda x: x if _plain(x) else f"({x})"  # noqa: E731
                    out.append(f"{wrap(num)}/{wrap(den)}")
            elif name == "sqrt":
                n = p.optional()
                body = p.group()
                root = f"<sup>{n}</sup>" if n else ""
                out.append(f"{root}√{body}" if _plain(body) and len(body) == 1 else f"{root}√({body})")
            elif name in ACCENTS:
                body = p.group()
                mark = ACCENTS[name]
                out.append("".join(ch + mark if ch.isalnum() else ch for ch in body) if "<" not in body else body)
            elif name in ("ce", "pu"):
                out.append(chem(p.raw_group()))
            elif name == "mathbb":
                body = p.group()
                out.append("".join(BLACKBOARD.get(ch, ch) for ch in body))
            elif name in PASS_ARG:
                body = p.group()
                out.append(f"<b>{body}</b>" if name in BOLD else body)
            elif name == "textcolor":
                p.group()
                out.append(p.group())
            elif name in DROP_ARG:
                p.group()
            elif name in ("begin", "end"):
                env = p.group()
                if env in ("array", "tabular"):
                    p.group()
                out.append(" ")
            elif name in ("left", "right", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "limits",
                          "nolimits"):
                pass
            elif name == "\\":
                out.append("<br/>")
            elif name in SYMBOLS:
                out.append(htmlmod.escape(SYMBOLS[name], quote=False))
            elif name in FUNCTIONS:
                out.append(" mod " if name in ("bmod", "mod") else name + " ")
            elif name == "binom":
                out.append(f"C({p.group()}, {p.group()})")
            elif name == "pmod":
                out.append(f" (mod {p.group()})")
            else:
                out.append(htmlmod.escape(name, quote=False))
        elif c in "^_":
            p.i += 1
            body = p.group()
            tag = "sup" if c == "^" else "sub"
            out.append(f"<{tag}>{body}</{tag}>")
        elif c in "{}":
            p.i += 1
        elif c in "&~":
            p.i += 1
            out.append(" ")
        elif c == "'":
            p.i += 1
            out.append("′")
        else:
            p.i += 1
            out.append(htmlmod.escape(c, quote=False))
    return "".join(out)


def latex_to_html(tex: str) -> str:
    return " ".join(convert(tex.strip()).split())
