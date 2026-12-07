"""Fill-in blanks drawn with CSS (an empty box with a width and a line under it,
e.g. `.gap { display:inline-block; min-width:1.6em; border-bottom:2px solid }`)
reach the reader as underscores as wide as the box; a box with text in it is
underlined; a box without a line stays empty. Anki's own cloze is bold.

    python tools/test_blanks.py      (Anki oracle venv)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from x4proanki.content import convert_side  # noqa: E402

GAP = ".card { font-size: 20px } .gap { display: inline-block; min-width: 1.6em; border-bottom: 2px solid #1a5fb4; }"
WIDE = ".card { font-size: 20px } .gap { display: inline-block; min-width: 3.2em; border-bottom: 2px solid #1a5fb4; }"
CASES = [
    ('audio—<span class="gap"></span> <span class="gap"></span>—that', GAP,
     "audio—<span>___</span> <span>___</span>—that"),
    ('<span class="gap">&nbsp;</span> went', WIDE, "<span>______</span> went"),
    ('<span class="gap">went</span>', WIDE, '<span style="text-decoration: underline">went</span>'),
    ('<span class="gap" style="font-weight:bold"></span>', WIDE, '<span style="font-weight: bold">______</span>'),
    ('<span style="min-width: 2em; border-bottom: none"></span>', GAP, "<span></span>"),
    ('<span style="min-width: 40px; border-bottom: 1px dashed red"></span>', GAP, "<span>____</span>"),
]


def main() -> int:
    ok = True
    for html, css, want in CASES:
        got = convert_side(html, css, lambda *a: None)
        good = want in got
        print(("ok   " if good else "FAIL ") + f"{html!r} -> {got!r}")
        ok &= good
    from anki.collection import Collection
    col = Collection(os.path.join(tempfile.mkdtemp(), "c.anki2"))
    n = col.new_note(col.models.by_name("Cloze"))
    n["Text"] = "The {{c1::deepfake}} is fake."
    col.add_note(n, 1)
    out = n.cards()[0].render_output(reload=True)
    q = convert_side(out.question_text, out.css, lambda *a: None, question=True)
    a = convert_side(out.answer_text, out.css, lambda *a: None)
    good = '<span style="font-weight: bold">[...]</span>' in q and '<span style="font-weight: bold">deepfake</span>' in a
    print(("ok   " if good else "FAIL ") + f"Anki cloze: {q!r} / {a!r}")
    ok &= good
    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
