"""Builds a collection of unusual Anki cards to check export and display.

    python tools/make_edge_collection.py OUT_DIR
Creates OUT_DIR/edge.anki2. Deck "Edge" holds one note per case (card types,
template features, filters, media, markup, scripts); deck "Edge States" holds
cards in each scheduling state (suspended, buried, learning, ...). Every front
starts with a case label like "E07" so screens can be matched to cases.
"""

from __future__ import annotations

import os
import sys
import time


def main(out_dir: str) -> None:
    from PyQt6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    from anki.collection import Collection

    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "edge.anki2")
    if os.path.exists(path):
        os.remove(path)
    col = Collection(path)
    media = col.media.dir()

    def picture(name: str, w: int, h: int, label: str, fmt: str | None = None, alpha: bool = False) -> None:
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 0) if alpha else QColor("white"))
        p = QPainter(img)
        p.setBrush(QColor("#999"))
        p.drawRect(w // 10, h // 10, w * 8 // 10, h * 8 // 10)
        p.setFont(QFont("Helvetica", max(12, h // 8)))
        p.setPen(QColor("black"))
        p.drawText(w // 5, h // 2, label)
        p.end()
        img.save(os.path.join(media, name), fmt)

    picture("edge_wide.png", 1600, 400, "wide 1600x400")
    picture("edge_tall.jpg", 300, 1400, "tall")
    picture("edge_alpha.png", 400, 300, "alpha", alpha=True)
    picture("edge_small.png", 40, 30, "s")
    picture("edge_occl.png", 800, 500, "Heart  Lung  Liver")
    picture("edge_webp.webp", 600, 200, "webp", "WEBP")
    with open(os.path.join(media, "edge_anim.gif"), "wb") as f:  # 1x1 black GIF
        f.write(bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b"))
    with open(os.path.join(media, "edge_vector.svg"), "w") as f:
        f.write('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">'
                '<rect width="200" height="100" fill="#ccc"/><text x="20" y="60" font-size="30">SVG</text></svg>')
    with open(os.path.join(media, "edge_sound.mp3"), "wb") as f:
        f.write(b"\xff\xfb\x90\x00" * 64)
    with open(os.path.join(media, "edge_broken.png"), "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\nnot really a png")

    edge = col.decks.id("Edge")
    conf = col.decks.config_dict_for_deck_id(edge)
    conf["new"]["perDay"] = 9999
    conf["rev"]["perDay"] = 9999
    col.decks.save(conf)

    def add(model: str, *values: str, deck: int = edge, tags: str = "") -> object:
        m = col.models.by_name(model)
        n = col.new_note(m)
        for i, v in enumerate(values):
            n.fields[i] = v
        if tags:
            n.tags = tags.split()
        col.add_note(n, deck)
        return n

    # --- card types -------------------------------------------------------
    add("Basic (and reversed card)", "E01 forward and reverse", "E01 뒷면")
    add("Basic (optional reversed card)", "E02 optional reverse filled", "E02 뒷면", "y")
    add("Basic (optional reversed card)", "E03 optional reverse empty", "E03 뒷면 (1장만)", "")
    add("Basic (type in the answer)", "E04 type-in: capital of France", "Paris")
    add("Cloze", "E05 {{c1::mitochondria::organelle}} is the {{c2::powerhouse}} of the {{c1::cell}}.", "E05 extra")
    add("Cloze", "E06 nested {{c1::outer {{c2::inner}} text}} end", "")
    add("Cloze", "E07 <table><tr><td>{{c1::H}}</td><td>hydrogen</td></tr><tr><td>{{c2::He}}</td>"
        "<td>helium</td></tr></table>", "")
    add("Cloze", r"E08 math cloze \(E = {{c1::mc^2}}\) and text {{c2::Einstein}}", "")

    cloze_type = col.models.copy(col.models.by_name("Cloze"), add=False)
    cloze_type["name"] = "Cloze (type in)"
    t = cloze_type["tmpls"][0]
    t["qfmt"] = "{{cloze:Text}}<br>{{type:cloze:Text}}"
    t["afmt"] = "{{cloze:Text}}<br>{{type:cloze:Text}}<br>{{Back Extra}}"
    col.models.add_dict(cloze_type)
    add("Cloze (type in)", "E09 cloze type-in: Seoul is in {{c1::Korea}}", "")

    # --- template features --------------------------------------------------
    feat = col.models.new("Edge Features")
    for name in ("Front", "Back", "Extra", "Reading", "Hint"):
        col.models.add_field(feat, col.models.new_field(name))
    tm = col.models.new_template("Card 1")
    tm["qfmt"] = ("{{Front}}{{#Extra}}<div class=ex>has extra: {{Extra}}</div>{{/Extra}}"
                  "{{^Extra}}<div>no extra</div>{{/Extra}}<br>{{hint:Hint}}"
                  "<div class=meta>Deck={{Deck}} Sub={{Subdeck}} Card={{Card}} Tags={{Tags}} Flag={{CardFlag}}</div>"
                  "<div>text: {{text:Back}}</div><div>furigana: {{furigana:Reading}}</div>"
                  "<div>kana: {{kana:Reading}}</div><div>kanji: {{kanji:Reading}}</div>"
                  "{{tts en_US:Front}}"
                  "<script>document.write('SCRIPT-RAN')</script><div id=js></div>")
    tm["afmt"] = "{{FrontSide}}<hr id=answer>{{Back}}<br>{{hint:Hint}}"
    col.models.add_template(feat, tm)
    feat["css"] = (".card { font-family: arial; font-size: 20px; text-align: center; }\n"
                   ".ex { color: blue; font-style: italic; }\n.meta { font-size: 12px; }\n"
                   ".nightMode .card { color: white; }\n@media (max-width: 600px) { .card { font-size: 40px; } }")
    col.models.add(feat)
    add("Edge Features", "E10 features with extra", "E10 <b>bold</b> back", "extra here",
        "日本[にほん] 語[ご]", "secret hint", tags="tag_a tag_b")
    add("Edge Features", "E11 features no extra", "E11 back", "", "", "")

    # --- media --------------------------------------------------------------
    add("Basic", "E12 images", '<img src="edge_wide.png"><br><img src="edge_tall.jpg"><br>'
        '<img src="edge_alpha.png"> <img src="edge_small.png" width=200>')
    add("Basic", "E13 odd images", '<img src="edge_anim.gif"> gif<br><img src="edge_webp.webp"> webp<br>'
        '<img src="edge_vector.svg"> svg<br><img src="edge_missing.png"> missing<br>'
        '<img src="edge_broken.png"> broken<br><img src="https://example.com/x.png"> remote')
    add("Basic", "E14 sound and video [sound:edge_sound.mp3]", "after sound [sound:edge_movie.mp4] after video")
    add("Basic", "E15 latex [latex]$\\sum_{i=1}^n i$[/latex] and [$]x^2[/$]", "back")
    add("Basic", r"E16 mathjax \(\frac{a}{b}\) \[\int_0^1 x\,dx\] \(\ce{H2O}\) \(\mathbb{R}\)", "back")

    # --- scripts and text ---------------------------------------------------
    add("Basic", "E17 العربية שלום right-to-left", "E17 emoji 😀🍎👍🏽 and 한中日 IPA ˈæpəl ʃ ŋ")
    add("Basic", "E18 complex scripts: हिन्दी ไทย ខ្មែរ", "back")
    add("Basic", "E19 lists", "<ul><li>one<ul><li>nested</li></ul></li><li>two</li></ul><ol><li>first</li>"
        "<li>second</li></ol>")
    add("Basic", "E20 code and quote", "<pre>def f(x):\n    return x * 2</pre><code>inline()</code>"
        "<blockquote>quoted text</blockquote>")
    add("Basic", "E21 marks", "<s>strike</s> <u>under</u> <sup>sup</sup> <sub>sub</sub> "
        "<span style='background-color: yellow'>highlight</span> <span style='color:#ff0000'>red</span> "
        "<span style='font-size: 40px'>big</span> <span style='font-size: 9px'>tiny</span>")
    add("Basic", "E22 details and links", "<details><summary>more</summary>hidden body</details>"
        "<a href='https://ankiweb.net'>a link</a> <iframe src='https://youtube.com/embed/x'></iframe> after iframe")
    add("Basic", "E23 entities &amp; &lt;tag&gt; &nbsp;nbsp &copy; <!-- comment --> end", "back")
    add("Basic", "E24 ruby <ruby>漢字<rt>かんじ</rt></ruby>", "back")
    add("Basic", "E25 display none <span style='display:none'>SPOILER</span> visible",
        "<div style='display: none'>answer hidden part</div> answer")
    add("Basic", "E26 empty back", "")
    add("Basic", "<img src='edge_wide.png'>", "E27 image only front")
    add("Basic", "E28 long " + " ".join(f"word{i}" for i in range(400)),
        "E28 long answer " + " ".join(f"answer{i}" for i in range(500)))
    add("Basic", "E29 big table", "<table border=1>" + "".join(
        f"<tr><td>row {r}</td>" + "".join(f"<td>c{c}</td>" for c in range(8)) + "</tr>" for r in range(30)) + "</table>")
    add("Basic", "E30 hr <hr> and divs <div><div><div>deep</div></div></div>", "back<hr>after hr")

    # --- image occlusion ----------------------------------------------------
    io = col.models.by_name("Image Occlusion")
    if io is None:
        col.add_image_occlusion_notetype()
        io = col.models.by_name("Image Occlusion")
    occl = ("{{c1::image-occlusion:rect:left=.05:top=.3:width=.25:height=.3:oi=1}}"
            "{{c2::image-occlusion:rect:left=.4:top=.3:width=.2:height=.3:oi=1}}"
            "{{c3::image-occlusion:ellipse:left=.7:top=.3:rx=.1:ry=.15:oi=1}}"
            "{{c4::image-occlusion:polygon:left=.1:top=.75:points=.1,.75 .3,.75 .2,.95:oi=1}}"
            "{{c5::image-occlusion:rect:left=.5:top=.7:width=.2:height=.1:angle=20:oi=1}}"
            "{{c0::image-occlusion:text:left=.75:top=.8:text=label:scale=1:fs=.08}}")
    col.add_image_occlusion_note(io["id"], os.path.join(media, "edge_occl.png"), occl, "E31 occlusion header",
                                 "E31 back extra", [])
    col.add_image_occlusion_note(io["id"], os.path.join(media, "edge_occl.png"),
                                 "{{c1::image-occlusion:rect:left=.05:top=.3:width=.25:height=.3}}"
                                 "{{c2::image-occlusion:rect:left=.4:top=.3:width=.2:height=.3}}",
                                 "E32 occlusion hide one", "", [])
    col.decks.select(edge)
    for nid in col.find_notes("note:\"Image Occlusion\""):
        col.set_deck(col.card_ids_of_note(nid), edge)

    # --- scheduling states --------------------------------------------------
    states = col.decks.id("Edge States")
    names = ["S1 new", "S2 suspended", "S3 buried", "S4 learning", "S5 relearning", "S6 review due",
             "S7 review future", "S8 flagged red", "S9 leech tagged"]
    cards = [col.get_card(add("Basic", n, n + " back", deck=states).card_ids()[0]) for n in names]
    today, now = col.sched.today, int(time.time())
    col.sched.suspend_cards([cards[1].id])
    col.sched.bury_cards([cards[2].id])
    for c, (typ, queue, due) in zip(cards[3:7], [(1, 1, now - 60), (3, 1, now - 60), (2, 2, today), (2, 2, today + 30)]):
        c.type, c.queue, c.due, c.ivl, c.factor, c.reps, c.left = typ, queue, due, 5, 2500, 3, 1
        col.update_card(c)
    col.set_user_flag_for_cards(1, [cards[7].id])
    n = cards[8].note()
    n.tags.append("leech")
    col.update_note(n)
    col.close()
    print("ok", path)


if __name__ == "__main__":
    main(sys.argv[1])
