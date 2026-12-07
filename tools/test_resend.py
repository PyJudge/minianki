"""Sync sends the decks again only when Anki has something new for them
(exporter.export_needed): after merging the reader's reviews alone, the export on
the reader stays; a change made in Anki makes it again, with the reason.

    python tools/test_resend.py      (Anki oracle venv)
"""

from __future__ import annotations

import ctypes as C
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge import log_line  # noqa: E402
from x4proanki import akffi, fmt  # noqa: E402
from x4proanki.exporter import KEEP_STATE_DAYS, export_decks, export_needed  # noqa: E402
from x4proanki.merger import CONFIG_KEY, merge_log  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


class Setup:
    """A collection with deck T (4 notes) exported to an SD folder."""

    def __init__(self, n: int = 4):
        from anki.collection import Collection

        self.tmp = tempfile.mkdtemp()
        self.col = Collection(os.path.join(self.tmp, "c.anki2"))
        m = self.col.models.by_name("Basic")
        self.did = self.col.decks.id("T")
        for i in range(n):
            note = self.col.new_note(m)
            note["Front"], note["Back"] = f"q{i}", f"a{i}"
            self.col.add_note(note, self.did)
        self.cids = sorted(self.col.find_cards('"deck:T"'))
        self.sd, self.state = os.path.join(self.tmp, "sd"), os.path.join(self.tmp, "state")
        os.makedirs(self.sd)
        time.sleep(1.1)  # notes added in an earlier second than the export
        self.export()

    def export(self) -> None:
        self.rep = export_decks(self.col, [self.did], self.sd, self.state)
        self.seq = 0

    def why(self) -> list[str]:
        ex = json.load(open(os.path.join(self.sd, "anki", "export.json")))
        return export_needed(self.col, self.sd, self.state, ex["roots"], ex["excluded"])

    def reader_answers(self, cids: list[int], extra: str = "", leech: bool = False) -> None:
        """The reader answers Good on `cids` (ankicore, as the firmware) and logs it."""
        export = json.load(open(os.path.join(self.sd, "anki", "export.json")))
        lib = akffi.load_lib()
        cfg, cutoff = fmt.akconfig(export["presets"][0]), fmt.akcutoff(export)
        raw = open(os.path.join(self.sd, "anki", "cards.bin"), "rb").read()
        n = fmt.RECORD_SIZE
        recs = {fmt.akcard_from_bytes(raw[i * n:(i + 1) * n]).id: fmt.akcard_from_bytes(raw[i * n:(i + 1) * n])
                for i in range(len(raw) // n)}
        lines = []
        now_ms = int(time.time() * 1000)
        for cid in cids:
            self.seq += 1
            t = akffi.AkTiming()
            at = now_ms + self.seq * 1000
            lib.h_timing(C.byref(cutoff), at // 1000, -time.localtime(at // 1000).tm_gmtoff // 60, C.byref(t))
            out, rl = akffi.AkCard(), akffi.AkRevlog()
            assert lib.h_answer(C.byref(recs[cid]), C.byref(cfg), C.byref(t), 3, at, 3000, C.byref(out),
                                C.byref(rl)) == 0
            line = log_line(self.rep.export_id, self.seq, 3, at, 3000, out, rl)
            lines.append(line[:line.rindex(",")] + ",1\n" if leech else line)
            self.last_ms = at
        if extra:
            self.seq += 1
            lines.append(extra.format(id=self.rep.export_id, seq=self.seq))
        with open(os.path.join(self.sd, "anki", "reviews.log"), "a") as f:
            f.write("".join(lines))

    def merge(self):
        return merge_log(self.col, self.sd, self.state)


def main() -> int:
    from anki.collection import Collection  # noqa: F401  (before the scheduler: import order)
    from anki.scheduler.v3 import CardAnswer

    # 1. Nothing anywhere: no reason to send.
    s = Setup()
    check(s.why() == [], "just exported, nothing changed: not sent again", s.why())

    # 2. Reviews on the reader only: merged into Anki, the reader's export stays.
    s.reader_answers(s.cids[:3])
    rep = s.merge()
    check(rep.reviews == 3 and rep.applied == 3, "three reader reviews merged", rep)
    check(s.why() == [], "reader reviews only: not sent again", s.why())
    # A second round on the same export (the reader starts a new log after a merge).
    s.reader_answers(s.cids[3:])
    rep = s.merge()
    check(rep.reviews == 1 and s.why() == [], "second merge of the same export: not sent again", (rep, s.why()))

    # 3. A note deleted on the reader: Anki deletes it too, still nothing to send.
    s = Setup()
    nid = s.col.get_card(s.cids[0]).nid
    s.reader_answers(s.cids[1:2], extra="D,{id},{seq}," + str(nid) + "," + str(int(time.time() * 1000)) + "\n")
    rep = s.merge()
    check(rep.notes_deleted == 1, "note deleted on the reader is deleted in Anki", rep)
    check(s.why() == [], "note deleted on the reader: not sent again", s.why())

    # 4. A note deleted in Anki: sent again.
    s = Setup()
    s.col.remove_notes([s.col.get_card(s.cids[0]).nid])
    why = s.why()
    check(any("deleted or moved away" in w for w in why), "note deleted in Anki: sent again", why)

    # 5. A card studied in Anki: sent again.
    s = Setup()
    card = s.col.get_card(s.cids[2])
    card.start_timer()
    states = s.col._backend.get_scheduling_states(card.id)
    s.col.sched.answer_card(s.col.sched.build_answer(card=card, states=states, rating=CardAnswer.GOOD))
    why = s.why()
    check(any("cards added or changed in Anki" in w for w in why), "card studied in Anki: sent again", why)
    s = Setup()
    s.col.sched.set_due_date([s.cids[3]], "5")
    why = s.why()
    check(any("cards added or changed in Anki" in w for w in why), "due date set in Anki: sent again", why)

    # 6. A card added in Anki: sent again.
    s = Setup()
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"], note["Back"] = "new", "card"
    s.col.add_note(note, s.did)
    why = s.why()
    check(any("cards added or changed" in w for w in why), "card added in Anki: sent again", why)

    # 7. Note text edited in Anki: sent again.
    s = Setup()
    note = s.col.get_card(s.cids[1]).note()
    note["Back"] = "edited"
    s.col.update_note(note)
    why = s.why()
    check(any("notes added or edited" in w for w in why), "note edited in Anki: sent again", why)

    # 8. Note type template edited: sent again.
    s = Setup()
    m = s.col.models.by_name("Basic")
    m["css"] += "\n.card { color: red; }"
    s.col.models.update_dict(m)
    why = s.why()
    check(any("note types" in w for w in why), "note type edited in Anki: sent again", why)

    # 9. Deck options and deck name: sent again.
    s = Setup()
    conf = s.col.decks.config_dict_for_deck_id(s.did)
    conf["new"]["perDay"] = 7
    s.col.decks.update_config(conf)
    why = s.why()
    check(any("options" in w for w in why), "deck options changed: sent again", why)
    s = Setup()
    deck = s.col.decks.get(s.did)
    deck["name"] = "T2"
    s.col.decks.save(deck)
    why = s.why()
    check(any("deck names" in w for w in why), "deck renamed: sent again", why)

    # 10. Card changed on both sides, Anki's kept: sent again (also after more merges).
    s = Setup()
    s.reader_answers([s.cids[0]])
    time.sleep(1.1)
    s.col.sched.suspend_cards([s.cids[0]])
    rep = s.merge()
    check(rep.revlog_only == 1, "card changed later in Anki keeps Anki's state", rep)
    why = s.why()
    check(any("Anki's kept" in w for w in why), "Anki's state kept: sent again", why)

    # 11. Decks chosen differ from the export (a deck added in the Sync window): sent again.
    s = Setup()
    other = s.col.decks.id("U")
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"], note["Back"] = "u", "u"
    s.col.add_note(note, other)
    why = export_needed(s.col, s.sd, s.state, [s.did, other], [])
    check(any("decks added" in w for w in why), "deck added to the reader: sent again", why)

    # 12. No record of the export on this computer / other device / add-on changed: sent again.
    s = Setup()
    for f in os.listdir(os.path.join(s.state, "exports")):
        os.remove(os.path.join(s.state, "exports", f))
    check(s.why() == ["this computer has no record of the reader's export"], "no snapshot: sent again", s.why())
    s = Setup()
    ex = json.load(open(os.path.join(s.sd, "anki", "export.json")))
    check(export_needed(s.col, s.sd, s.state, ex["roots"], ex["excluded"], device="x3") != [],
          "other reader model: sent again")
    snap = os.path.join(s.state, "exports", s.rep.export_id + ".json")
    d = json.load(open(snap))
    d["converter"] = "old"
    json.dump(d, open(snap, "w"))
    check(s.why() == ["the add-on changed since the last export"], "add-on changed: sent again", s.why())

    # 14. A flag changed in Anki (Anki leaves mod as it is): sent again.
    s = Setup()
    s.col.set_user_flag_for_cards(1, [s.cids[0]])
    why = s.why()
    check(why == ["1 card flags changed in Anki"], "flag changed in Anki: sent again", why)

    # 15. Custom study adds new cards for today (the deck's count goes down): sent again.
    s = Setup()
    s.col.decks.select(s.did)
    s.col.sched.extend_limits(5, 0)
    why = s.why()
    check(why == ["today's study counts changed in Anki"], "Custom study extends today's limit: sent again", why)

    # 16. Studied in Anki in a sibling deck not on the reader: the parent's count changed.
    s = Setup(n=0)
    a, b = s.col.decks.id("P::A"), s.col.decks.id("P::B")
    for d in (a, b):
        note = s.col.new_note(s.col.models.by_name("Basic"))
        note["Front"] = f"x{d}"
        s.col.add_note(note, d)
    time.sleep(1.1)
    s.did = a
    s.export()
    card = s.col.get_card(s.col.find_cards('"deck:P::B"')[0])
    card.start_timer()
    s.col.sched.answer_card(s.col.sched.build_answer(
        card=card, states=s.col._backend.get_scheduling_states(card.id), rating=CardAnswer.GOOD))
    why = s.why()
    check(why == ["today's study counts changed in Anki"], "parent's count changed by a sibling: sent again", why)
    # Reader reviews counted into the parent by the merge are not a change.
    s = Setup(n=0)
    a = s.col.decks.id("P::A")
    for i in range(2):
        note = s.col.new_note(s.col.models.by_name("Basic"))
        note["Front"] = f"y{i}"
        s.col.add_note(note, a)
    s.cids = sorted(s.col.find_cards('"deck:P::A"'))
    time.sleep(1.1)
    s.did = a
    s.export()
    s.reader_answers(s.cids)
    rep = s.merge()
    p = s.col.decks.get(s.col.decks.id("P"))
    check(rep.studied_today == 2 and p["newToday"][1] == 2, "reader's new cards counted in the parent too", p["newToday"])
    check(s.why() == [], "counts added by the merge: not sent again", s.why())

    # 17. Changed on both sides, the reader later: its whole card wins, as in Anki's sync
    # (schedule, deck and flag), and nothing is left to send.
    s = Setup()
    sub = s.col.decks.id("T::S")
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"] = "s"
    s.col.add_note(note, sub)
    time.sleep(1.1)
    s.export()
    s.col.set_deck([s.cids[0]], sub)
    s.col.set_user_flag_for_cards(3, [s.cids[0]])
    time.sleep(1.1)
    s.reader_answers([s.cids[0]])
    rep = s.merge()
    c = s.col.get_card(s.cids[0])
    check(rep.applied == 1 and c.did == s.did and c.user_flag() == 0,
          "reader answered later: its deck and flag win", (rep, c.did, c.user_flag()))
    check(s.why() == [], "after the reader's card won: not sent again", s.why())
    # Only the flag changed in Anki, the reader answers later: the reader's card (no flag) wins.
    s = Setup()
    s.col.set_user_flag_for_cards(2, [s.cids[1]])
    time.sleep(1.1)
    s.reader_answers([s.cids[1]])
    rep = s.merge()
    check(rep.applied == 1 and s.col.get_card(s.cids[1]).user_flag() == 0 and s.why() == [],
          "flag set in Anki, reader answered later: reader's card wins", (rep, s.why()))
    # A flag set on the reader wins too.
    s = Setup()
    s.reader_answers([], extra="F,{id},{seq}," + str(s.cids[2]) + ",1," + str(int(time.time() * 1000)) + "\n")
    rep = s.merge()
    check(s.col.get_card(s.cids[2]).user_flag() == 1 and s.why() == [], "flag set on the reader arrives",
          (rep, s.why()))

    # 19. Siblings of a note answered on the reader today are buried in Anki, as Anki does
    # when answering (deck options' bury settings); the reader hides them too: not resent.
    def two_sided(bury_new: bool, bury_rev: bool = False) -> Setup:
        s = Setup(n=0)
        conf = s.col.decks.config_dict_for_deck_id(s.did)
        conf["new"]["bury"], conf["rev"]["bury"] = bury_new, bury_rev
        s.col.decks.update_config(conf)
        note = s.col.new_note(s.col.models.by_name("Basic (and reversed card)"))
        note["Front"], note["Back"] = "front", "back"
        s.col.add_note(note, s.did)
        s.cids = sorted(s.col.find_cards('"deck:T"'))
        time.sleep(1.1)
        s.export()
        return s

    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0]])
    rep = s.merge()
    q = s.col.get_card(s.cids[1]).queue
    check(q == -2 and any("buried until tomorrow" in n for n in rep.notes), "new sibling buried (bury new on)",
          (q, rep.notes))
    check(s.why() == [], "sibling buried by the merge: not sent again", s.why())
    s = two_sided(bury_new=False)
    s.reader_answers([s.cids[0]])
    s.merge()
    check(s.col.get_card(s.cids[1]).queue == 0, "bury new off: sibling not buried", s.col.get_card(s.cids[1]).queue)
    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0], s.cids[1]])  # a sibling the reader answered keeps its answer
    s.merge()
    check(s.col.get_card(s.cids[1]).queue != -2, "sibling answered on the reader not buried",
          s.col.get_card(s.cids[1]).queue)
    # Answered from the new queue, a review sibling is not buried (gathered earlier in Anki).
    s = two_sided(bury_new=True, bury_rev=True)
    s.col.sched.set_due_date([s.cids[1]], "0")
    time.sleep(1.1)
    s.export()
    s.reader_answers([s.cids[0]])
    s.merge()
    check(s.col.get_card(s.cids[1]).queue == 2, "new answer does not bury a review sibling",
          s.col.get_card(s.cids[1]).queue)

    # 20. Review fixes (2026-12-08).
    # 1) A card deleted in Anki and answered on the reader today, siblings buried: the
    #    merge goes through once, its review joins the history, nothing counted twice.
    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0]])
    s.col.remove_cards_and_orphaned_notes([s.cids[0]]) if hasattr(s.col, "remove_cards_and_orphaned_notes") \
        else s.col.db.execute("delete from cards where id = ?", s.cids[0])
    try:
        rep = s.merge()
        merged = True
    except Exception as e:  # noqa: BLE001
        rep, merged = e, False
    check(merged and rep.deleted == 1, "card deleted in Anki, answered on the reader: merge succeeds", rep)
    # 9) its review is in the history, as Anki's sync keeps it
    check(s.col.db.scalar("select count() from revlog where cid = ?", s.cids[0]) == 1,
          "review of a card deleted in Anki joins the history")
    again = s.merge() if os.path.exists(os.path.join(s.sd, "anki", "reviews.log")) else None
    check(again is None, "log retired after the merge (no second count)", again)

    # 2) A note edited on another device before the export, arriving later by AnkiWeb with
    #    an older mod than the export: still a change.
    s = Setup()
    nid = s.col.get_card(s.cids[1]).nid
    s.col.db.execute("update notes set flds = ?, mod = ? where id = ?", "changed\x1fback",
                     int(time.time()) - 3600, nid)
    why = s.why()
    check(any("notes added or edited" in w for w in why), "note edited elsewhere with an older mod: sent again", why)
    s = Setup()
    m = s.col.models.by_name("Basic")
    s.col.db.execute("update notetypes set mtime_secs = ? where id = ?", int(time.time()) - 3600, m["id"])
    why = s.why()
    check(any("note types" in w for w in why), "note type changed with an older mod: sent again", why)

    # 3) A card moved in Anki and answered later on the reader: back in its deck, and
    #    today's count goes to that deck.
    s = Setup()
    other = s.col.decks.id("U")
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"] = "u"
    s.col.add_note(note, other)
    time.sleep(1.1)
    s.export()
    s.col.set_deck([s.cids[0]], other)
    time.sleep(1.1)
    s.reader_answers([s.cids[0]])
    rep = s.merge()
    t_new, u_new = s.col.decks.get(s.did)["newToday"][1], s.col.decks.get(other)["newToday"][1]
    check(s.col.get_card(s.cids[0]).did == s.did and t_new == 1 and u_new == 0,
          "moved card back on the reader's deck, counted there", (t_new, u_new))

    # 4) A sibling buried by the merge stays buried through a later merge of the same
    #    export that only changes its flag.
    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0]])
    s.merge()
    s.reader_answers([], extra="F,{id},{seq}," + str(s.cids[1]) + ",1," + str(int(time.time() * 1000)) + "\n")
    s.merge()
    c = s.col.get_card(s.cids[1])
    check(c.queue == -2 and c.user_flag() == 1, "buried sibling stays buried after a flag-only merge",
          (c.queue, c.user_flag()))

    # 5) A card buried at the export, answered on the reader (which unburied it on a later
    #    day): counted as a new card answered today.
    s = Setup()
    s.col.sched.bury_cards([s.cids[0]], manual=False)
    time.sleep(1.1)
    s.export()
    s.reader_answers([s.cids[0]])
    rep = s.merge()
    check(rep.studied_today == 1 and s.col.decks.get(s.did)["newToday"][1] == 1,
          "answer to a card exported buried counts as a new card", rep)

    # 6) Studied in Anki, then only flagged on the reader: Anki's study stays (Anki's sync:
    #    a flag change does not move the card's time), the reader's flag is dropped, and
    #    Anki's card goes back to the reader.
    s = Setup()
    card = s.col.get_card(s.cids[0])
    card.start_timer()
    s.col.sched.answer_card(s.col.sched.build_answer(
        card=card, states=s.col._backend.get_scheduling_states(card.id), rating=CardAnswer.GOOD))
    s.reader_answers([], extra="F,{id},{seq}," + str(s.cids[0]) + ",1," + str(int(time.time() * 1000) + 5000)
                     + "\n")
    rep = s.merge()
    c = s.col.get_card(s.cids[0])
    check(c.type == 1 and c.user_flag() == 0 and rep.revlog_only == 1,
          "reader flag only vs Anki study: Anki's card stays", (c.type, c.user_flag(), rep))
    check(any("Anki's kept" in w for w in s.why()), "Anki's card sent back to the reader", s.why())

    # 7) The deck's own desired retention goes out with its preset; changing it resends.
    s = Setup(n=0)
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"] = "dr"
    s.col.add_note(note, s.did)
    d = s.col.decks.get(s.did)
    d["desiredRetention"] = 70
    s.col.decks.save(d)
    time.sleep(1.1)
    s.export()
    ex = json.load(open(os.path.join(s.sd, "anki", "export.json")))
    dr = ex["presets"][ex["decks"][0]["preset"]]["desired_retention"]
    check(abs(dr - 0.70) < 1e-6, "deck's own desired retention exported", dr)
    d = s.col.decks.get(s.did)
    d["desiredRetention"] = 80
    s.col.decks.save(d)
    why = s.why()
    check(any("options" in w for w in why), "deck's desired retention changed: sent again", why)

    # 8) The reader's winning card keeps its answer time as its modification time.
    s = Setup()
    s.reader_answers([s.cids[2]])
    s.merge()
    check(s.col.get_card(s.cids[2]).mod == s.last_ms // 1000, "merged card's mod = the reader's answer time",
          (s.col.get_card(s.cids[2]).mod, s.last_ms // 1000))

    # 10) A leech answer on the reader tags the note also when Anki's card wins; no resend
    #     for the tag alone when the reader's card wins.
    s = Setup()
    s.reader_answers([s.cids[0]], leech=True)
    s.merge()
    check(s.col.get_card(s.cids[0]).note().has_tag("leech") and s.why() == [],
          "leech tagged (reader wins), not sent again for the tag", s.why())
    s = Setup()
    s.reader_answers([s.cids[1]], leech=True)
    time.sleep(1.1)
    s.col.sched.suspend_cards([s.cids[1]])  # changed in Anki after the reader: Anki wins
    rep = s.merge()
    check(rep.revlog_only == 1 and s.col.get_card(s.cids[1]).note().has_tag("leech"),
          "leech tagged also when Anki's card wins", rep)

    # A note edited in Anki, then leech-tagged by the merge: the edit still goes out.
    s = Setup()
    note = s.col.get_card(s.cids[3]).note()
    note["Back"] = "edited in Anki"
    s.col.update_note(note)
    s.reader_answers([s.cids[3]], leech=True)
    s.merge()
    why = s.why()
    check(any("notes added or edited" in w for w in why), "Anki's note edit not hidden by the leech tag", why)

    # 11) Merge state of exports not merged for KEEP_STATE_DAYS shrinks to its seq, and
    #     its snapshot file goes; the current export keeps everything.
    s = Setup()
    s.reader_answers([s.cids[0]])
    s.merge()
    old_id = s.rep.export_id
    merged = s.col.get_config(CONFIG_KEY)
    merged[old_id]["merged_at"] = int(time.time()) - (KEEP_STATE_DAYS + 1) * 86400
    s.col.set_config(CONFIG_KEY, merged)
    snap = os.path.join(s.state, "exports", old_id + ".json")
    os.utime(snap, (time.time() - (KEEP_STATE_DAYS + 1) * 86400,) * 2)
    s.export()
    st = s.col.get_config(CONFIG_KEY)
    check(set(st[old_id]) == {"seq", "merged_at"} and st[old_id]["seq"] == 1 and not os.path.exists(snap),
          "old export's state shrinks to its seq, snapshot removed", st[old_id])
    check(os.path.exists(os.path.join(s.state, "exports", s.rep.export_id + ".json")), "current snapshot kept")

    # 21. Second review round (2026-12-08).
    # A reader not synced for KEEP_STATE_DAYS while another reader got exports: its
    # trimmed state still merges (the reader's cards.bin stands in for the snapshot).
    s = Setup()
    s.reader_answers([s.cids[0]])
    s.merge()
    merged = s.col.get_config(CONFIG_KEY)
    merged[s.rep.export_id]["merged_at"] = int(time.time()) - (KEEP_STATE_DAYS + 1) * 86400
    s.col.set_config(CONFIG_KEY, merged)
    export_decks(s.col, [s.did], os.path.join(s.tmp, "sd2"), s.state)  # the other reader
    s.reader_answers([s.cids[1]])
    try:
        rep = s.merge()
        ok_merge = rep.reviews == 1
    except Exception as e:  # noqa: BLE001
        rep, ok_merge = e, False
    check(ok_merge, "trimmed export of a reader left unsynced still merges", rep)
    # A snapshot goes by its export's last merge, not by when it was exported.
    s = Setup()
    s.reader_answers([s.cids[0]])
    s.merge()  # merged now
    snap = os.path.join(s.state, "exports", s.rep.export_id + ".json")
    os.utime(snap, (time.time() - (KEEP_STATE_DAYS + 1) * 86400,) * 2)  # exported long ago
    export_decks(s.col, [s.did], os.path.join(s.tmp, "sd2"), s.state)
    check(os.path.exists(snap) and s.why() == [], "recently merged export keeps its snapshot", s.why())

    # A sibling buried by the merge after Anki changed it: the change still goes out.
    s = two_sided(bury_new=True)
    s.col.sched.reposition_new_cards([s.cids[1]], starting_from=1000, step_size=1, randomize=False,
                                     shift_existing=False)
    s.reader_answers([s.cids[0]])
    s.merge()
    why = s.why()
    check(s.col.get_card(s.cids[1]).queue == -2 and any("cards added or changed" in w for w in why),
          "sibling repositioned in Anki, then buried: still sent", why)
    s = two_sided(bury_new=True)
    s.col.set_user_flag_for_cards(3, [s.cids[1]])
    s.reader_answers([s.cids[0]])
    s.merge()
    why = s.why()
    check(any("flags changed" in w for w in why), "sibling flagged in Anki, then buried: still sent", why)

    # Only a flag changed on the reader: the schedule is left alone. Here the sibling the
    # merge buried yesterday was unburied by Anki at the day rollover (which leaves mod
    # as it is, rslib bury_and_suspend.rs unbury_on_day_rollover): it stays unburied.
    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0]])
    s.merge()
    mod = s.col.get_card(s.cids[1]).mod
    s.col.db.execute("update cards set queue = 0 where id = ?", s.cids[1])  # the rollover's unbury
    s.reader_answers([], extra="F,{id},{seq}," + str(s.cids[1]) + ",1," + str(int(time.time() * 1000)) + "\n")
    s.merge()
    c = s.col.get_card(s.cids[1])
    check(c.queue == 0 and c.user_flag() == 1 and c.mod == mod, "flag-only merge leaves the schedule as it is",
          (c.queue, c.user_flag(), c.mod == mod))

    # The collection rolled back after a merge (a backup restored): the reader's merged
    # log names a seq Anki no longer has, so Anki's state goes back to the reader.
    import shutil
    s = Setup()
    s.col.close()
    shutil.copy(os.path.join(s.tmp, "c.anki2"), os.path.join(s.tmp, "before.anki2"))
    from anki.collection import Collection
    s.col = Collection(os.path.join(s.tmp, "c.anki2"))
    s.reader_answers([s.cids[0], s.cids[1]])
    s.merge()
    check(s.why() == [], "after the merge: nothing to send", s.why())
    s.col.close()
    shutil.copy(os.path.join(s.tmp, "before.anki2"), os.path.join(s.tmp, "c.anki2"))
    s.col = Collection(os.path.join(s.tmp, "c.anki2"))
    why = s.why()
    check(any("collection restored" in w for w in why), "collection restored from before the merge: sent again", why)
    # Every answer undone on the reader: the log is retired with its seq recorded, no resend.
    s = Setup()
    s.reader_answers([s.cids[0]], extra="U,{id},1\n")
    rep = s.merge()
    check(s.why() == [], "all answers undone on the reader: not sent again", (rep.notes, s.why()))
    # A kept export's merge record is bounded: past MAX_MERGED_CARDS the decks go out again.
    import x4proanki.exporter as exporter_mod
    s = Setup()
    s.reader_answers([s.cids[0], s.cids[1]])
    s.merge()
    limit = exporter_mod.MAX_MERGED_CARDS
    exporter_mod.MAX_MERGED_CARDS = 1
    why = s.why()
    exporter_mod.MAX_MERGED_CARDS = limit
    check(any("merge record starts again" in w for w in why), "merge record past its bound: sent again", why)

    # 22. Third review round (agy, 2026-12-08).
    # F2) A deck deleted on the reader (an X line), checked again in the Sync window: the
    #     reader hides it while that log is there, so the decks go out again.
    from x4proanki import readerdecks
    s = Setup()
    s.reader_answers([], extra="X,{id},{seq},0," + str(int(time.time() * 1000)) + "\n")
    rd = readerdecks.read(s.col, s.sd)
    readerdecks.add(s.col, rd, s.did)  # checked again in the Sync window
    s.merge()
    why = export_needed(s.col, s.sd, s.state, rd.roots, rd.excluded)
    check(any("deleted on the reader" in w for w in why), "deck deleted on the reader, added again: sent", why)

    # F3) "Today only" limits are compared on the export's day only: set again the next
    #     day to the same value, it still goes out (the reader drops an old day's limit).
    s = Setup()
    d = s.col.decks.get(s.did)
    d["newLimitToday"] = {"limit": 50, "today": s.col.sched.today}
    s.col.decks.save(d)
    time.sleep(1.1)
    s.export()
    path = os.path.join(s.sd, "anki", "export.json")
    ex = json.load(open(path))
    ex["today"] -= 1  # exported yesterday, with yesterday's "today only" limit 50
    json.dump(ex, open(path, "w"))
    snap = os.path.join(s.state, "exports", s.rep.export_id + ".json")
    sj = json.load(open(snap))
    sj["export"]["today"] -= 1
    json.dump(sj, open(snap, "w"))
    why = s.why()
    check(any("options" in w for w in why), "today-only limit set again the next day: sent", why)

    # F4) The reader deletes the last note of a note type: not a note type change.
    s = Setup(n=1)
    m = s.col.models.by_name("Cloze")
    note = s.col.new_note(m)
    note["Text"] = "{{c1::x}}"
    s.col.add_note(note, s.did)
    time.sleep(1.1)
    s.export()
    s.reader_answers([], extra="D,{id},{seq}," + str(note.id) + "," + str(int(time.time() * 1000)) + "\n")
    s.merge()
    why = s.why()
    check(not any("note types" in w for w in why), "last note of a note type deleted on the reader: no type change",
          why)

    # F5) Burying follows Anki's sync per sibling: a sibling changed in Anki after the
    #     reader's answer is not buried; one buried gets the answer's time; a note deleted
    #     on the reader buries nothing.
    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0]])
    answer_s = s.last_ms // 1000
    time.sleep(1.1)
    s.col.sched.reposition_new_cards([s.cids[1]], starting_from=500, step_size=1, randomize=False,
                                     shift_existing=False)  # in Anki, after the reader's answer
    s.merge()
    check(s.col.get_card(s.cids[1]).queue == 0, "sibling changed in Anki after the answer: not buried",
          s.col.get_card(s.cids[1]).queue)
    s = two_sided(bury_new=True)
    s.reader_answers([s.cids[0]])
    answer_s = s.last_ms // 1000
    s.merge()
    c = s.col.get_card(s.cids[1])
    check(c.queue == -2 and c.mod == answer_s, "buried sibling's time = the reader's answer time",
          (c.queue, c.mod, answer_s))
    s = two_sided(bury_new=True)
    nid = s.col.get_card(s.cids[0]).nid
    s.reader_answers([s.cids[0]], extra="D,{id},{seq}," + str(nid) + "," + str(int(time.time() * 1000) + 3000)
                     + "\n")
    rep = s.merge()
    check(rep.notes_deleted == 1 and not any("buried" in n for n in rep.notes),
          "note deleted on the reader: its siblings not reported buried", rep.notes)

    # 18. Images: same content written again is not a change; new content or an image
    # missing at the export and added since is.
    from PyQt6.QtGui import QImage
    from x4proanki import fontgen
    fontgen.ensure_app()

    def image(path: str, gray: int) -> None:
        img = QImage(40, 20, QImage.Format.Format_RGB32)
        img.fill(gray * 0x010101)
        img.save(path, "PNG")

    s = Setup(n=0)
    pic = os.path.join(s.col.media.dir(), "pic.png")
    image(pic, 0x80)
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"], note["Back"] = "q <img src=pic.png>", "a <img src=later.png>"
    s.col.add_note(note, s.did)
    time.sleep(1.1)
    s.export()
    check(s.why() == [], "images as exported: not sent again", s.why())
    data = open(pic, "rb").read()
    time.sleep(1.1)
    open(pic, "wb").write(data)  # same content, new modification time
    check(s.why() == [], "image rewritten with the same content: not sent again", s.why())
    image(pic, 0x20)
    why = s.why()
    check(why == ["1 images changed or added in Anki"], "image replaced under the same name: sent again", why)
    s.export()
    image(os.path.join(s.col.media.dir(), "later.png"), 0x40)
    why = s.why()
    check(why == ["1 images changed or added in Anki"], "image missing at the export, added since: sent again", why)

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
