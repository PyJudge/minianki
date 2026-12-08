"""Merge edge cases: buried / filtered cards, a card changed in Anki after the
reader's answer, damaged log lines, a reader clock running ahead, the backup hook,
a merge without this computer's record of the export, and logs of other profiles
or other exports.

    python tools/test_merge_edges.py      (Anki oracle venv, like test_merge.py)
"""

from __future__ import annotations

import ctypes as C
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge import Reader  # noqa: E402,F401  (other tests take it from here)
from x4proanki import akffi, fmt  # noqa: E402
from x4proanki.exporter import ExportError, export_decks  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402

ok = True


def check(cond, msg):
    global ok
    if not cond:
        ok = False
        print("FAIL:", msg)


def main() -> int:
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    col.set_config("fsrs", True)
    m = col.models.by_name("Basic")
    did = col.decks.id("T")
    for i in range(6):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"q{i}", f"a{i}"
        col.add_note(n, did)
    cids = sorted(col.find_cards('"deck:T"'))
    sd, state = os.path.join(tmp, "sd"), os.path.join(tmp, "state")
    os.makedirs(sd)

    # A folder named like ours but not written by the add-on is never replaced.
    os.makedirs(os.path.join(sd, "Anki"))
    open(os.path.join(sd, "Anki", "my notes.txt"), "w").write("keep me")
    try:
        export_decks(col, [did], sd, state)
        check(False, "foreign anki folder was replaced")
    except ExportError:
        pass
    check(os.path.exists(os.path.join(sd, "Anki", "my notes.txt")), "foreign folder kept")
    os.remove(os.path.join(sd, "Anki", "my notes.txt"))
    os.rmdir(os.path.join(sd, "Anki"))

    rep = export_decks(col, [did], sd, state)
    reader = Reader(sd, rep.export_id)
    now = int(time.time() * 1000)
    for i, cid in enumerate(cids[:4]):
        reader.answer(cid, 3, now + i * 1000)
    # card 5 is answered with the reader's clock an hour ahead
    ahead = now + 3_600_000
    reader.answer(cids[5], 3, ahead)
    reader.write("A,garbage,line\nA," + rep.export_id + ",99,not-a-number" + ",0" * 22 + "\n")

    # In Anki meanwhile: card 0 buried (a sibling was studied), card 1 moved into a filtered deck.
    col.sched.bury_cards([cids[0]], manual=False)
    fid = col.decks.new_filtered("F")
    fd = col.decks.get(fid)
    fd["terms"] = [[f"cid:{cids[1]}", 10, 0]]
    col.decks.save(fd)
    col.sched.rebuild_filtered_deck(fid)
    check(col.get_card(cids[1]).odid == did, "card 1 is in the filtered deck")
    # card 2 also reviewed in Anki, after the reader's answer -> Anki's state is newer
    c2 = col.get_card(cids[2])
    c2.timer_started = time.time() - 3
    col.sched.answer_card(col.sched.build_answer(card=c2, states=col._backend.get_scheduling_states(c2.id), rating=0))
    anki_c2 = fmt.akcard_from_card(col.get_card(cids[2]))
    col.db.execute("update cards set mod = ? where id = ?", now // 1000 + 1000, cids[2])
    # cards 0 and 1 were buried / moved before the reader's answers
    col.db.execute(f"update cards set mod = ? where id in ({cids[0]}, {cids[1]})", now // 1000 - 10)

    backups = []
    res = merge_log(col, sd, state, before_write=lambda: backups.append(1))
    print(res)
    check(backups == [1], "backup hook called once before writing")
    check(any("damaged" in n for n in res.notes), "damaged lines reported")
    got2 = fmt.akcard_from_card(col.get_card(cids[2]))
    check(res.revlog_only == 1 and (got2.ctype, got2.queue, got2.due, got2.reps) ==
          (anki_c2.ctype, anki_c2.queue, anki_c2.due, anki_c2.reps), "Anki newer: its state kept")
    check(col.db.scalar("select count() from revlog where cid=?", cids[2]) == 2, "card 2: both histories joined")
    for cid in (cids[0], cids[1], cids[3], cids[5]):
        got, exp = fmt.akcard_from_card(col.get_card(cid)), reader.cards[cid]
        check((got.ctype, got.queue, got.due, got.reps) == (exp.ctype, exp.queue, exp.due, exp.reps),
              f"reader schedule applied to card {cids.index(cid)}")
    c1 = col.get_card(cids[1])
    check(c1.did == did and c1.odid == 0, "card 1 back in its home deck")
    check(res.applied == 4, f"applied 4 (buried and filtered included), got {res.applied}")

    # Second merge of the same export: the reader studies card 5 again. Its first
    # answer (clock ahead) is already in the revlog and must not count as Anki's.
    reader.answer(cids[5], 3, ahead + 600_000)
    reader.write()
    res2 = merge_log(col, sd, state)
    print(res2)
    check(res2.applied == 1, f"clock ahead: applied ({res2})")
    check(col.db.scalar("select count() from revlog where cid=?", cids[5]) == 2, "card 5 has two reviews")

    # A flag change leaves the card's time as it is, as in Anki (rslib card/mod.rs
    # set_card_flag): a card changed in Anki keeps Anki's state against a flag set on
    # the reader, whatever the flag's time; a card unchanged in Anki takes the reader's.
    rep3 = export_decks(col, [did], sd, state)
    a, b, c = cids[0], cids[1], cids[3]
    t0 = int(time.time())
    col.set_user_flag_for_cards(3, [a])  # Anki: A changed (flag, and its time moved on)
    # A change in Anki stamps the card with the time of that change, after the export.
    time.sleep(1.1)
    col.db.execute("update cards set mod = ? where id = ?", int(time.time()), a)
    col.set_user_flag_for_cards(3, [b])  # Anki: B flagged only (time as exported)
    log = (f"F,{rep3.export_id},1,{a},1,{t0 * 1000}\n"   # reader marks A after Anki's change
           f"F,{rep3.export_id},2,{b},0,{t0 * 1000}\n"   # reader unmarks B
           f"F,{rep3.export_id},3,{c},1\n")               # older firmware: no time; C unchanged in Anki
    open(os.path.join(sd, "anki", "reviews.log"), "w").write(log)
    res3 = merge_log(col, sd, state)
    print(res3)
    check(col.get_card(a).user_flag() == 3, "Anki's change wins over a reader flag (A)")
    check(col.get_card(b).user_flag() == 3, "Anki's flag wins over a reader flag, same card time (B)")
    check(col.get_card(c).user_flag() == 1, "reader flag on a card unchanged in Anki (C)")
    # B's line sets what the reader already had (no flag): not a change made there.
    check(res3.flags == 1 and res3.revlog_only == 1, f"flag counts ({res3})")

    # A merged log still on the reader (the sync stopped before removing it) does not
    # block the next export.
    check(os.path.exists(os.path.join(sd, "anki", "reviews.log")), "the merged log is still there")
    try:
        export_decks(col, [did], sd, state)
    except ExportError as e:
        check(False, f"a merged log blocked the export: {e}")

    # The add-on was removed and installed again: Anki deleted user_files with this
    # computer's record of the reader. Without it every card counts as changed on both
    # sides: the later change wins; a flag alone (no card time) does not win.
    rep4 = export_decks(col, [did], sd, state)
    os.remove(os.path.join(state, "states", rep4.export_id + ".json"))
    reader = Reader(sd, rep4.export_id)
    t1 = int(time.time() * 1000) + 5000
    x, y, z, w = cids[0], cids[1], cids[3], cids[4]
    reader.answer(x, 3, t1)          # unchanged in Anki -> the reader's state
    reader.answer(y, 3, t1 + 1000)   # changed in Anki after the answer -> Anki's state
    reader.write(f"F,{rep4.export_id},3,{z},0,{t1 + 2000}\n")  # flag only on z; w untouched
    reader.seq = 3
    cy = col.get_card(y)
    cy.due += 7
    col.update_card(cy)
    col.db.execute("update cards set mod = ? where id = ?", t1 // 1000 + 500, y)
    anki_y = fmt.akcard_from_card(col.get_card(y))
    w_before = fmt.akcard_from_card(col.get_card(w))
    res4 = merge_log(col, sd, state)
    print(res4)
    check(any("no record of the export" in n for n in res4.notes), "missing record: said so")
    gx = fmt.akcard_from_card(col.get_card(x))
    check((gx.due, gx.reps, gx.interval) == (reader.cards[x].due, reader.cards[x].reps, reader.cards[x].interval),
          "no snapshot: reader's answer applied (unchanged in Anki)")
    gy = fmt.akcard_from_card(col.get_card(y))
    check((gy.due, gy.reps) == (anki_y.due, anki_y.reps) and res4.revlog_only == 2,
          f"no snapshot: Anki's later change kept ({res4})")
    check(col.get_card(z).user_flag() == 1 and res4.flags == 0, "no snapshot: a flag alone leaves Anki's card")
    check(bytes(fmt.akcard_from_card(col.get_card(w))) == bytes(w_before), "no snapshot: untouched card unchanged")

    # The same reader synced from another profile (no snapshot there, none of its
    # cards): refused, the log kept for the right profile.
    from testclock import Collection
    other = Collection(os.path.join(tmp, "other.anki2"))
    rep6 = export_decks(col, [did], sd, state)
    os.remove(os.path.join(state, "states", rep6.export_id + ".json"))
    open(os.path.join(sd, "anki", "reviews.log"), "w").write(f"F,{rep6.export_id},1,{x},1,{t1 + 9000}\n")
    for case in ("export.json names the collection", "exported before 1.3.1 (no collection id)"):
        if case.startswith("exported before"):
            ej = os.path.join(sd, "anki", "export.json")
            e0 = json.load(open(ej))
            del e0["collection"]
            json.dump(e0, open(ej, "w"))
        try:
            merge_log(other, sd, os.path.join(tmp, "other-state"))
            check(False, f"another profile merged the log ({case})")
        except RuntimeError as e:
            check("another Anki profile" in str(e) or "none of its cards" in str(e), f"other profile refused, {case}: {e}")
        check(os.path.exists(os.path.join(sd, "anki", "reviews.log")), f"the log stays for the right profile ({case})")
    # Another profile holding the same cards (an .apkg import keeps card ids) is
    # refused by the collection id: here a copy of the collection with another id.
    os.remove(os.path.join(sd, "anki", "reviews.log"))
    rep7 = export_decks(col, [did], sd, state)
    os.remove(os.path.join(state, "states", rep7.export_id + ".json"))
    open(os.path.join(sd, "anki", "reviews.log"), "w").write(f"F,{rep7.export_id},1,{x},1,{t1 + 9000}\n")
    other.close()
    col.close()
    shutil.copy(os.path.join(tmp, "c.anki2"), os.path.join(tmp, "other2.anki2"))
    col = Collection(os.path.join(tmp, "c.anki2"))
    other = Collection(os.path.join(tmp, "other2.anki2"))
    other.set_config(fmt.COLLECTION_ID_KEY, "0123456789abcdef")
    check(other.db.scalar("select 1 from cards where id = ?", x), "the copy holds the exported cards")
    try:
        merge_log(other, sd, os.path.join(tmp, "other-state"))
        check(False, "a collection with another id merged the log")
    except RuntimeError as e:
        check("another Anki profile" in str(e), f"other collection id refused: {e}")
    other.close()
    os.remove(os.path.join(sd, "anki", "reviews.log"))

    # Lines of an export that is no longer on the reader (they were merged before it was
    # replaced; the reader skips them too) are not merged again: kept in the log on the
    # computer, marked as not merged.
    rep5 = export_decks(col, [did], sd, state)
    col.set_user_flag_for_cards(0, [x])
    open(os.path.join(sd, "anki", "reviews.log"), "w").write(
        f"F,{rep4.export_id},1,{x},1,{t1 + 9000}\nF,{rep5.export_id},1,{w},1,{t1 + 9500}\n")
    res5 = merge_log(col, sd, state)
    check(res5.flags == 1 and col.get_card(x).user_flag() == 0 and col.get_card(w).user_flag() == 1,
          f"only the current export's lines are merged ({res5})")
    kept = sorted(os.listdir(os.path.join(state, "logs")))
    text = open(os.path.join(state, "logs", [n for n in kept if rep5.export_id in n][-1])).read()
    check(text.splitlines()[0].startswith("#F," + rep4.export_id) and text.splitlines()[1].startswith("F,"),
          f"the other export's line is kept, marked: {text!r}")

    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
