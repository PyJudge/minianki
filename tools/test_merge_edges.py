"""Merge edge cases: buried / filtered cards, a card changed in Anki after the
reader's answer, damaged log lines, a reader clock running ahead, and the backup hook.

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

from test_merge import log_line  # noqa: E402
from x4proanki import akffi, fmt  # noqa: E402
from x4proanki.exporter import ExportError, export_decks  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402

ok = True


def check(cond, msg):
    global ok
    if not cond:
        ok = False
        print("FAIL:", msg)


class Reader:
    """Answers cards like the firmware and writes its reviews.log."""

    def __init__(self, sd: str, export_id: str):
        self.sd, self.export_id = sd, export_id
        export = json.load(open(os.path.join(sd, "anki", "export.json")))
        self.lib = akffi.load_lib()
        self.cfg = fmt.akconfig(export["presets"][0])
        self.cutoff = fmt.akcutoff(export)
        raw = open(os.path.join(sd, "anki", "cards.bin"), "rb").read()
        self.cards = {}
        for i in range(len(raw) // fmt.RECORD_SIZE):
            a = fmt.akcard_from_bytes(raw[i * fmt.RECORD_SIZE:i * fmt.RECORD_SIZE + C.sizeof(akffi.AkCard)])
            self.cards[a.id] = a
        self.lines: list[str] = []
        self.seq = 0

    def answer(self, cid: int, rating: int, at_ms: int) -> None:
        t = akffi.AkTiming()
        self.lib.h_timing(C.byref(self.cutoff), at_ms // 1000, -time.localtime(at_ms // 1000).tm_gmtoff // 60,
                          C.byref(t))
        out, rl = akffi.AkCard(), akffi.AkRevlog()
        assert self.lib.h_answer(C.byref(self.cards[cid]), C.byref(self.cfg), C.byref(t), rating, at_ms, 3000,
                                 C.byref(out), C.byref(rl)) == 0
        self.seq += 1
        self.lines.append(log_line(self.export_id, self.seq, rating, at_ms, 3000, out, rl))
        self.cards[cid] = out

    def write(self, extra: str = "") -> None:
        with open(os.path.join(self.sd, "anki", "reviews.log"), "w") as f:
            f.write("".join(self.lines) + extra)


def main() -> int:
    from anki.collection import Collection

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
    col.db.execute("update cards set mod = ? where id = ?", t0 - 100, a)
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
    check(res3.flags == 1 and res3.revlog_only == 2, f"flag counts ({res3})")

    # A log already merged that is back as reviews.log (the reader kept it when
    # the Sync had no decks to send) does not block the next export.
    merged_log = [n for n in os.listdir(os.path.join(sd, "anki")) if n.startswith(f"reviews.merged-{rep3.export_id}")]
    shutil.copy(os.path.join(sd, "anki", merged_log[0]), os.path.join(sd, "anki", "reviews.log"))
    try:
        export_decks(col, [did], sd, state)
    except ExportError as e:
        check(False, f"a merged log blocked the export: {e}")

    # The add-on was removed and installed again: Anki deleted user_files with the
    # export's snapshot. The merge uses the reader's cards.bin, where the firmware
    # rewrote each answered card (new state, mtime = answer time); flags and
    # deletions leave a record as exported.
    rep4 = export_decks(col, [did], sd, state)
    os.remove(os.path.join(state, "exports", rep4.export_id + ".json"))
    reader = Reader(sd, rep4.export_id)
    t1 = int(time.time() * 1000) + 5000
    x, y, z, w = cids[0], cids[1], cids[3], cids[4]
    reader.answer(x, 3, t1)          # unchanged in Anki -> the reader's state
    reader.answer(y, 3, t1 + 1000)   # changed in Anki after the answer -> Anki's state
    reader.write(f"F,{rep4.export_id},3,{z},0,{t1 + 2000}\n")  # flag only on z; w untouched
    reader.seq = 3
    cards_path = os.path.join(sd, "anki", "cards.bin")
    raw = bytearray(open(cards_path, "rb").read())
    for i in range(len(raw) // fmt.RECORD_SIZE):
        rec = raw[i * fmt.RECORD_SIZE:(i + 1) * fmt.RECORD_SIZE]
        cid = fmt.akcard_from_bytes(bytes(rec)).id
        if cid in (x, y):  # as AnkiReviewActivity writes an answered card
            tail = list(fmt.RECORD_TAIL.unpack(bytes(rec[-fmt.RECORD_TAIL.size:])))
            tail[4] = (t1 if cid == x else t1 + 1000) // 1000
            raw[i * fmt.RECORD_SIZE:(i + 1) * fmt.RECORD_SIZE] = (fmt.akcard_bytes(reader.cards[cid])
                                                                  + fmt.RECORD_TAIL.pack(*tail))
    open(cards_path, "wb").write(raw)
    cy = col.get_card(y)
    cy.due += 7
    col.update_card(cy)
    col.db.execute("update cards set mod = ? where id = ?", t1 // 1000 + 500, y)
    anki_y = fmt.akcard_from_card(col.get_card(y))
    w_before = fmt.akcard_from_card(col.get_card(w))
    res4 = merge_log(col, sd, state)
    print(res4)
    check(any("no record of the export" in n for n in res4.notes), "missing snapshot: the reader's cards.bin used")
    gx = fmt.akcard_from_card(col.get_card(x))
    check((gx.due, gx.reps, gx.interval) == (reader.cards[x].due, reader.cards[x].reps, reader.cards[x].interval),
          "no snapshot: reader's answer applied (unchanged in Anki)")
    gy = fmt.akcard_from_card(col.get_card(y))
    check((gy.due, gy.reps) == (anki_y.due, anki_y.reps) and res4.revlog_only == 1,
          "no snapshot: Anki's later change kept")
    check(col.get_card(z).user_flag() == 0 and res4.flags == 1, "no snapshot: the reader's flag applied")
    check(bytes(fmt.akcard_from_card(col.get_card(w))) == bytes(w_before), "no snapshot: untouched card unchanged")

    # The same reader synced from another profile (no snapshot there, none of its
    # cards): refused, the log kept for the right profile.
    from anki.collection import Collection
    other = Collection(os.path.join(tmp, "other.anki2"))
    rep6 = export_decks(col, [did], sd, state)
    os.remove(os.path.join(state, "exports", rep6.export_id + ".json"))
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
    os.remove(os.path.join(state, "exports", rep7.export_id + ".json"))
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

    # A reader's card file from another export is refused, the collection untouched.
    rep5 = export_decks(col, [did], sd, state)
    os.remove(os.path.join(state, "exports", rep5.export_id + ".json"))
    open(os.path.join(sd, "anki", "reviews.log"), "w").write(
        f"F,{rep4.export_id},1,{x},1,{t1 + 9000}\n")
    try:
        merge_log(col, sd, state)
        check(False, "a log of another export was merged without its snapshot")
    except RuntimeError as e:
        check("another export" in str(e), f"other export refused: {e}")

    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
