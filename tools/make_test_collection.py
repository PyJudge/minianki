"""Builds a varied test collection for visual checks on the simulator.

    python tools/make_test_collection.py OUT_DIR
Creates OUT_DIR/test.anki2 with decks in Korean, Japanese/Chinese, English with
IPA and sounds, math, cloze, an image and a table; FSRS on; a few cards due and
two answered Again today.
"""

from __future__ import annotations

import os
import sys
import time


def main(out_dir: str) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    from anki.collection import Collection  # first: anki.cards imports it
    from anki.cards import FSRSMemoryState

    os.makedirs(out_dir, exist_ok=True)
    col = Collection(os.path.join(out_dir, "test.anki2"))
    col.set_config("fsrs", True)
    media = col.media.dir()

    img = QImage(1000, 620, QImage.Format.Format_RGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.setPen(QColor("black"))
    p.setBrush(QColor("#ddd"))
    p.drawEllipse(120, 60, 760, 500)
    p.setBrush(QColor("#888"))
    p.drawEllipse(420, 230, 180, 150)
    p.setFont(QFont("Helvetica", 46))
    p.drawText(440, 170, "membrane")
    p.drawText(450, 450, "nucleus")
    p.end()
    img.save(os.path.join(media, "cell diagram.jpg"))

    basic = col.models.by_name("Basic")
    cloze = col.models.by_name("Cloze")

    def add(deck: str, front: str, back: str, model=basic) -> int:
        did = col.decks.id(deck)
        n = col.new_note(model)
        if model is cloze:
            n["Text"], n["Back Extra"] = front, back
        else:
            n["Front"], n["Back"] = front, back
        col.add_note(n, did)
        return n.id

    add("한국어::어휘", "사과", "apple<br><i>사과를 먹었다.</i> — I ate an apple.")
    add("한국어::어휘", "도서관", "library<br>저는 매일 <b>도서관</b>에 가요.")
    add("한국어::어휘", "얼마나 오래 걸려요?",
        "How long does it take?<br><span style='font-size:12px;color:#888'>Polite form, used with strangers.</span>")
    add("日本語", "<ruby>勉強<rt>べんきょう</rt></ruby>", "study 学习 (xuéxí)")
    add("日本語", "食べる", "<ruby>食<rt>た</rt></ruby>べる — to eat")
    add("English", "ubiquitous [sound:ubiquitous.mp3]",
        "<span style='color:red'>/juːˈbɪkwɪtəs/</span><br>present, appearing, or found everywhere"
        "<br><font size=2 color=gray>Latin ubique 'everywhere'</font>")
    add("English", "through", "/θruː/ — <u>prep.</u> moving in one side and out of the other")
    add("Science", "Euler's identity", r"\(e^{i\pi} + 1 = 0\)")
    add("Science", "Quadratic formula", r"\[x = \frac{-b \pm \sqrt{b^2-4ac}}{2a}\]")
    add("Science", "Gaussian integral", r"\(\int_{-\infty}^{\infty} e^{-x^2}\,dx = \sqrt{\pi}\)")
    add("Science", "Cell", '<img src="cell diagram.jpg"><br>The basic structural unit of all organisms.')
    add("Science", "Planets", "<table><tr><th>Planet</th><th>Moons</th></tr><tr><td>Earth</td><td>1</td></tr>"
        "<tr><td>Mars</td><td>2</td></tr><tr><td>Jupiter</td><td>95</td></tr></table>")
    add("Science", "The {{c1::mitochondria}} is the powerhouse of the {{c2::cell}}.", "", model=cloze)

    now = int(time.time())
    today = col.sched.today
    sci = sorted(col.find_cards('"deck:Science"'))
    kor = sorted(col.find_cards('"deck:한국어::어휘"'))
    for cid in sci[:2] + kor[:1]:
        c = col.get_card(cid)
        c.type, c.queue, c.ivl, c.due, c.factor, c.reps = 2, 2, 6, today, 2500, 3
        c.memory_state = FSRSMemoryState(stability=6.0, difficulty=5.5)
        c.last_review_time = now - 6 * 86400
        col.update_card(c)
    # two Again answers today (they seed the practice round)
    for cid in (sci[2], kor[1]):
        col.db.execute("insert into revlog (id,cid,usn,ease,ivl,lastIvl,factor,time,type) values (?,?,-1,1,-600,0,0,8000,0)",
                       now * 1000 - 3_600_000 + cid % 1000, cid)
    col.close()
    print("ok", out_dir)


if __name__ == "__main__":
    main(sys.argv[1])
