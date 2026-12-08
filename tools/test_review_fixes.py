"""Fixes from the review of 1.1.0 (docs/DESIGN.md section 6), one check or more each:

 2. a buried note stays buried on the reader when only some of its decks are made again;
 3. a card buried by hand in Anki after the reader answered it keeps Anki's state (the
    later change wins); buried before, the reader's answer wins;
 6. templates that show {{Subdeck}} or {{Type}}: a renamed deck or note type is a change;
 7. a learning step kept in days is a day-learn answer (the revlog holds it as days);
 8. answers of a log added again, then today's answers of the same card: today's start
    from the reader's state at the last sync;
 9. the time zone check counts days by local dates (a 25-hour day is one day);
10. the flag colour survives a merge the reader's card wins;
11. an image replaced under the same name, size and time is converted anew;
12. keep_logs = 0 keeps no log;
23. state.json is written with room for what the reader adds;
27. a card studied on the reader and in Anki the same day counts once as a new card
    and once as a review.

    QT_QPA_PLATFORM=offscreen python tools/test_review_fixes.py      (Anki oracle venv)
"""

from __future__ import annotations

import json
import os
import sys
import time
import types
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge import Reader, reader_cards  # noqa: E402
from test_resend import Setup  # noqa: E402
from x4proanki import checks, exporter, fmt, merger, readerstate  # noqa: E402
from x4proanki.exporter import compare, export_decks  # noqa: E402
from x4proanki.merger import missing_reviews, read_log  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def read(sd: str, name: str) -> dict:
    return json.load(open(os.path.join(sd, "anki", name)))


def answer_in_anki(s: Setup, cid: int) -> None:
    from anki.scheduler.v3 import CardAnswer

    card = s.col.get_card(cid)
    card.start_timer()
    s.col.sched.answer_card(s.col.sched.build_answer(
        card=card, states=s.col._backend.get_scheduling_states(card.id), rating=CardAnswer.GOOD))


def make_due(s: Setup, cid: int) -> None:
    """A review card due today."""
    s.col.db.execute("update cards set type = 2, queue = 2, due = ?, ivl = 5, factor = 2500, reps = 3 where id = ?",
                     s.col.sched.today, cid)


def today(s: Setup, key: str) -> int:
    v = s.col.decks.get(s.did).get(key) or [0, 0]
    return v[1] if v[0] == s.col.sched.today else 0


def main() -> int:
    # 27. The same card on both sides the same day: counted once.
    s = Setup()
    x, y, z = s.cids[:3]
    answer_in_anki(s, x)
    check(today(s, "newToday") == 1, "Anki counted its own answer to a new card")
    time.sleep(1.1)
    s.reader_answers([x])  # the reader still had it as a new card
    rep = s.merge()
    check(rep.reviews == 1 and today(s, "newToday") == 1 and rep.studied_today == 0,
          "new card answered on the reader and in Anki: one new card today", (today(s, "newToday"), rep))
    s.reader_answers([y])
    s.merge()
    check(today(s, "newToday") == 2, "another new card on the reader only: counted", today(s, "newToday"))
    answer_in_anki(s, z)
    s.merge()
    check(today(s, "newToday") == 3, "a new card in Anki only: counted by Anki alone", today(s, "newToday"))
    s = Setup()
    x, y = s.cids[:2]
    make_due(s, x)
    make_due(s, y)
    time.sleep(1.1)
    s.export()
    s.reader_answers([x, y])  # the reader first this time, merged after Anki's answer
    time.sleep(1.1)
    answer_in_anki(s, x)
    check(today(s, "revToday") == 1, "Anki counted its own review")
    rep = s.merge()
    check(rep.reviews == 2 and today(s, "revToday") == 2 and today(s, "newToday") == 0,
          "due review answered on both sides: one review today (and the reader's other one)",
          (today(s, "revToday"), today(s, "newToday")))
    check(s.col.db.scalar("select count() from revlog where cid = ?", x) == 2, "both answers are in the history")

    # 3. Buried by hand in Anki after the reader's answer: Anki's card stays, as the later
    # change does in Anki's sync. Buried before the answer: the reader's card wins.
    s = Setup()
    x = s.cids[0]
    s.reader_answers([x])
    time.sleep(2.1)
    s.col.sched.bury_cards([x], manual=True)
    rep = s.merge()
    c = s.col.get_card(x)
    check(rep.revlog_only == 1 and rep.applied == 0 and c.queue == -3 and c.type == 0,
          "buried in Anki after the reader's answer: Anki's card stays buried", (rep, c.queue, c.type))
    check(s.col.db.scalar("select count() from revlog where cid = ?", x) == 1, "the reader's review is in the history")
    check(any("cards added or changed" in w for w in s.why()), "and Anki's card goes back to the reader", s.why())
    s = Setup()
    x = s.cids[0]
    s.col.sched.bury_cards([x], manual=True)
    time.sleep(2.1)
    s.reader_answers([x])
    rep = s.merge()
    c = s.col.get_card(x)
    check(rep.applied == 1 and c.queue == 1 and c.type == 1, "buried in Anki before the reader's answer: the answer wins",
          (rep, c.queue, c.type))
    check(s.why() == [], "and nothing is left to send", s.why())

    # 10. The reader knows a flag as on or off; the colour is kept on this computer.
    s = Setup()
    x = s.cids[0]
    s.col.set_user_flag_for_cards(4, [x])
    time.sleep(1.1)
    s.export()
    check(readerstate.load(s.state, s.rep.export_id)["cards"][str(x)]["flag"] == 4 and s.why() == [],
          "the exported flag's colour is kept in the reader state")
    s.col.set_user_flag_for_cards(0, [x])  # changed in Anki (the flag does not move the card's time)
    time.sleep(1.1)
    s.reader_answers([x])
    rep = s.merge()
    check(rep.applied == 1 and s.col.get_card(x).user_flag() == 4, "the reader's card wins: its flag is blue again",
          s.col.get_card(x).user_flag())
    eid, seq, now = s.rep.export_id, s.seq, int(time.time() * 1000)
    with open(os.path.join(s.sd, "anki", "reviews.log"), "a") as f:
        f.write(f"F,{eid},{seq + 1},{x},0,{now}\nF,{eid},{seq + 2},{x},1,{now + 1}\n")  # off, then on again
    s.merge()
    check(s.col.get_card(x).user_flag() == 4 and
          readerstate.load(s.state, eid)["cards"][str(x)]["flag"] == 4, "turned off and on again on the reader: still blue",
          s.col.get_card(x).user_flag())

    # 2. A note with cards in two decks, buried on the reader; only one of the decks is
    # made again: the note stays in state.json "buried" (its card in the deck that stays
    # is hidden by that list alone).
    s = Setup(n=0)
    k, r = s.col.decks.id("P::K"), s.col.decks.id("P::R")
    conf = s.col.decks.config_dict_for_deck_id(k)
    conf["new"]["bury"] = True
    s.col.decks.update_config(conf)
    for i in range(2):
        note = s.col.new_note(s.col.models.by_name("Basic (and reversed card)"))
        note["Front"], note["Back"] = f"front {i}", f"back {i}"
        s.col.add_note(note, k)
    first, second, other, other2 = sorted(s.col.find_cards('"deck:P::K"'))
    s.col.set_deck([second, other2], r)  # each note: one card in K, one in R
    time.sleep(1.1)
    s.did = s.col.decks.id("P")
    s.export()
    reader = Reader(s.sd)
    reader.answer(second, 3, int(time.time() * 1000) + 1000)  # in R: the reader hides the note's new card in K
    reader.write(bury=[(s.nid(second), readerstate.BURY_NEW)])
    note = s.col.new_note(s.col.models.by_name("Basic"))  # a card added to R: R is made again, K stays
    note["Front"] = "added"
    s.col.add_note(note, r)
    s.merge()
    ch = compare(s.col, s.sd, s.state, [s.did], [])
    check(s.col.get_card(first).queue == -2 and r in ch.decks and k not in ch.decks,
          "the sibling in K is buried in Anki; R is to be made again, K stays", (s.col.get_card(first).queue, ch.decks))
    export_decks(s.col, [s.did], s.sd, s.state, changes=ch)
    st = read(s.sd, "state.json")
    check(st.get("buried") == [s.nid(second) * 8 + readerstate.BURY_NEW], "the note is still buried on the reader",
          st.get("buried"))
    check(reader_cards(s.sd)[first].queue == 0 and s.why() == [], "K was not made again, and nothing is left to send",
          s.why())

    # 6. Templates showing the deck's or the note type's name.
    for field, rename in (("Subdeck", "deck"), ("Type", "type"), ("Deck", "deck")):
        s = Setup()
        m = s.col.models.by_name("Basic")
        m["tmpls"][0]["qfmt"] = "{{Front}} <i>{{" + field + "}}</i>"
        s.col.models.update_dict(m)
        time.sleep(1.1)
        s.export()
        check(s.why() == [], f"{{{{{field}}}}} in a template, nothing changed: not sent again", s.why())
        if rename == "deck":
            s.col.decks.rename(s.col.decks.get(s.did), "T renamed")
        else:
            m = s.col.models.by_name("Basic")
            m["name"] = "Basic renamed"
            s.col.models.update_dict(m)
        ch = compare(s.col, s.sd, s.state, [s.did], [])
        check(ch.decks == {s.did}, f"{{{{{field}}}}} shown and the {rename} renamed: the deck is made again",
              (ch.decks, ch.reasons))
    s = Setup()
    m = s.col.models.by_name("Basic")
    m["name"] = "Basic renamed"
    s.col.models.update_dict(m)
    check(s.why() == [], "a note type renamed that no template shows: not sent again", s.why())
    for field, change in (("Tags", "tag"), ("CardFlag", "flag")):
        s = Setup()
        m = s.col.models.by_name("Basic")
        m["tmpls"][0]["afmt"] += "<br>{{" + field + "}}"
        s.col.models.update_dict(m)
        time.sleep(1.1)
        s.export()
        if change == "tag":
            note = s.col.get_card(s.cids[0]).note()
            note.add_tag("shown")
            s.col.update_note(note)
        else:
            s.col.set_user_flag_for_cards(2, [s.cids[0]])
        ch = compare(s.col, s.sd, s.state, [s.did], [])
        check(ch.decks == {s.did} and any("edited in Anki, for 1 cards" in r for r in ch.reasons),
              f"{{{{{field}}}}} shown and a {change} changed: the card's text is made again", ch.reasons)

    # 7. The queue an answer started from, by its revlog fields (answers added again).
    def from_queue(last_ivl: int, kind: int) -> int:
        return merger._from_queue(types.SimpleNamespace(revlog=(1, last_ivl, 0, kind, 0)))

    check([from_queue(0, 0), from_queue(-600, 0), from_queue(2, 0), from_queue(1, 2), from_queue(5, 1),
           from_queue(-86400, 0)] == [0, 1, 3, 3, 2, 1],
          "new, learning, day-learn (steps in days are positive), relearn in days, review, a long step in seconds")
    s = Setup()
    conf = s.col.decks.config_dict_for_deck_id(s.did)
    conf["new"]["delays"] = [1, 2880]  # the second step is two days
    s.col.decks.update_config(conf)
    time.sleep(1.1)
    s.export()
    reader = Reader(s.sd)
    now = int(time.time() * 1000)
    reader.answer(s.cids[0], 3, now)  # new -> the step of two days
    reader.answer(s.cids[0], 3, now + 2 * 86400 * 1000)  # answered from the day-learn queue
    reader.write()
    first, second = read_log(open(os.path.join(s.sd, "anki", "reviews.log")).read()).answers
    check(first.card.queue == 3 and second.revlog[1] > 0 and merger._from_queue(second) == 3,
          "the reader's log of a day-learn answer reads as one", (first.card.queue, second.revlog))

    # 8. A kept log is added again (the collection lost its review) and the same card is
    # answered today: today's answer starts from the reader's state at the last sync (a
    # due review), not from where the old log left the card.
    s = Setup()
    x = s.cids[0]
    reader = Reader(s.sd)
    reader.answer(x, 3, int(time.time() * 1000) - 2 * 86400 * 1000)  # two days ago: new -> learning
    reader.write()
    s.merge()
    exporter.finish_sync(s.sd)
    old_row = s.col.db.scalar("select id from revlog where cid = ?", x)
    make_due(s, x)  # since then it became a review, due today
    time.sleep(1.1)
    s.export()
    s.col.db.execute("delete from revlog where id = ?", old_row)  # the collection rolled back that review
    n, paths = missing_reviews(s.col, s.state)
    s.reader_answers([x])
    rep = s.merge(readd=paths)
    check(n == 1 and rep.readded == 1 and rep.reviews == 2, "the old review is added again with today's", (n, rep))
    check(today(s, "revToday") == 1 and today(s, "newToday") == 0, "today's answer counts as a review",
          (today(s, "revToday"), today(s, "newToday")))

    # 11. Another image saved under the same name, with the same size and time.
    from PyQt6.QtGui import QImage
    from x4proanki import fontgen
    fontgen.ensure_app()

    def image(path: str, gray: int) -> None:
        img = QImage(40, 20, QImage.Format.Format_RGB32)
        img.fill(gray * 0x010101)
        img.save(path, "PNG")

    def reader_images(s: Setup) -> dict[str, int]:
        """The deck's PNGs on the reader: name -> the gray of its first pixel."""
        out = {}
        for folder, _dirs, names in os.walk(os.path.join(s.sd, "anki", "decks", str(s.did))):
            for name in names:
                if name.endswith(".png"):
                    out[name] = QImage(os.path.join(folder, name)).pixelColor(0, 0).red()
        return out

    s = Setup(n=0)
    pic = os.path.join(s.col.media.dir(), "pic.png")
    image(pic, 0x30)
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"], note["Back"] = "q <img src=pic.png>", "a"
    s.col.add_note(note, s.did)
    time.sleep(1.1)
    s.export()
    before, st = reader_images(s), os.stat(pic)
    for gray in range(0xC0, 0x100):  # a lighter gray whose file is as long
        image(pic, gray)
        if os.path.getsize(pic) == st.st_size:
            break
    os.utime(pic, (st.st_atime, st.st_mtime))
    check(os.path.getsize(pic) == st.st_size and int(os.stat(pic).st_mtime) == int(st.st_mtime),
          "another image under the same name, size and time", (os.path.getsize(pic), st.st_size))
    ch = compare(s.col, s.sd, s.state, [s.did], [])
    export_decks(s.col, [s.did], s.sd, s.state, changes=ch)
    after = reader_images(s)
    check(ch.reasons == ["1 images changed or added in Anki"] and len(after) == 1 and set(after) != set(before)
          and list(after.values())[0] > list(before.values())[0] + 0x40,
          "the reader gets the new image, not the one converted before", (ch.reasons, before, after))

    # 12. keep_logs = 0: no log is kept, merged or discarded.
    s = Setup()
    s.reader_answers([s.cids[0]])
    rep = s.merge(keep_logs=0)
    check(rep.reviews == 1 and not os.path.exists(os.path.join(s.state, "logs")), "keep_logs 0: the merged log is not kept")
    check(readerstate.archive_log(s.state, "c", "e", "A,line\n", 0) is None, "nor any other")
    s.reader_answers([s.cids[1]])
    s.col.set_config(fmt.COLLECTION_ID_KEY, "another-collection")  # the reader's export is not this collection's
    export_decks(s.col, [s.did], s.sd, s.state, discard_pending=True, keep_logs=0)
    check(not os.path.exists(os.path.join(s.state, "logs")), "keep_logs 0: a discarded log is not kept either")
    s.reader_answers([s.cids[2]])
    s.col.set_config(fmt.COLLECTION_ID_KEY, "a-third-collection")
    export_decks(s.col, [s.did], s.sd, s.state, discard_pending=True)
    logs = os.listdir(os.path.join(s.state, "logs"))
    check(len(logs) == 1 and logs[0].startswith("discarded-"), "by default the discarded log is kept", logs)

    # 23. state.json leaves room for what the reader adds (its firmware version, counts):
    # a state within 256 bytes of the reader's limit is cut as one over it.
    s = Setup(n=300)
    now = int(time.time() * 1000)
    for i, cid in enumerate(s.cids):  # every card answered Again today: 300 cards in the practice list
        s.col.db.execute("insert into revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
                         "values (?, ?, -1, 1, -60, -60, 0, 1000, 0)", now - 5000 + i, cid)
    s.export()
    whole = os.path.getsize(os.path.join(s.sd, "anki", "state.json"))
    check(len(read(s.sd, "state.json")["decks"][0]["mistakes"]) == 300, "300 cards in the practice list", whole)
    limit, exporter.MAX_STATE_JSON = exporter.MAX_STATE_JSON, whole + 100
    try:
        s.export()
    finally:
        exporter.MAX_STATE_JSON = limit
    size = os.path.getsize(os.path.join(s.sd, "anki", "state.json"))
    check(size <= whole + 100 - 256 and read(s.sd, "state.json")["decks"][0]["mistakes"] == [],
          "100 bytes under the limit is too close: written without the practice list", (whole, size))

    # A card whose /anki holds only the marker of a Wi-Fi send that died at once is the
    # reader's, not someone's own folder: the decks can be written there.
    s = Setup()
    card = os.path.join(s.tmp, "card")
    os.makedirs(os.path.join(card, "anki"))
    open(os.path.join(card, "anki", "sending.json"), "w").write('{"export_id": "0123456789abcdef"}')
    export_decks(s.col, [s.did], card, os.path.join(s.tmp, "card-state"))
    check(sorted(os.listdir(os.path.join(card, "anki"))) == ["decks", "export.json", "state.json"],
          "a folder with only the marker of an unfinished send takes an export", os.listdir(os.path.join(card, "anki")))
    open(os.path.join(s.tmp, "notes.txt"), "w").close()
    os.makedirs(os.path.join(s.tmp, "own", "anki"))
    open(os.path.join(s.tmp, "own", "anki", "notes.txt"), "w").close()
    try:
        export_decks(s.col, [s.did], os.path.join(s.tmp, "own"), os.path.join(s.tmp, "card-state"))
        check(False, "someone's own anki folder took an export")
    except exporter.ExportError as e:
        check("did not write" in str(e), "someone's own anki folder is still refused", e)

    # 9. The time zone check on a day of 25 hours (clocks set back): an answer half an
    # hour into yesterday is yesterday's, also 48.5 hours before today's end.
    tz, zone = os.environ.get("TZ"), ZoneInfo("America/New_York")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    real_time = checks.time.time
    try:
        now = datetime(2026, 11, 1, 12, 0, tzinfo=zone).timestamp()  # the clocks went back at 2:00 this morning
        last = datetime(2026, 10, 31, 4, 30, tzinfo=zone).timestamp()
        cutoff = datetime(2026, 11, 2, 4, 0, tzinfo=zone).timestamp()
        col = types.SimpleNamespace(sched=types.SimpleNamespace(today=100, day_cutoff=int(cutoff)),
                                    get_config=lambda key, default=None: 4)
        log = types.SimpleNamespace(answers=[types.SimpleNamespace(answered_ms=int(last * 1000))])
        checks.time.time = lambda: now
        check(cutoff - last > 2 * 86400 and checks.days_before(now, last, 4) == 1, "yesterday was 25 hours long")
        check(checks.clock_problem(col, {"day": 99, "decks": [{"new": 1}]}, log) is None,
              "the reader counted that answer yesterday, as Anki does: no time zone warning")
        check(checks.clock_problem(col, {"day": 98, "decks": [{"new": 1}]}, log) is not None,
              "counted a day earlier: the warning")
        check(checks.days_before(now, datetime(2026, 11, 1, 3, 59, tzinfo=zone).timestamp(), 4) == 1 and
              checks.days_before(now, datetime(2026, 11, 1, 4, 0, tzinfo=zone).timestamp(), 4) == 0,
              "the day starts at the rollover hour")
    finally:
        checks.time.time = real_time
        os.environ.pop("TZ") if tz is None else os.environ.update(TZ=tz)
        time.tzset()

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
