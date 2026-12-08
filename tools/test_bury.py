"""Bury siblings lasts the day, as in Anki: after answering one card of a note, its
sibling stays out of the queue and the deck list counts also after leaving the
deck (or sleeping) and opening it again. The reader once kept the buried notes
only while the deck was open, so the sibling came back as "1 left".

Anki buries per kind (rslib/src/scheduler/bury_and_suspend.rs): an answer hides
the note's other new, review or interday learning cards as its deck's options say,
except kinds gathered before the answered card's. For each option set (CASES),
builds a deck of two-card notes; the reader answers a few cards (Good, Undo), leaves
the deck and opens it again (or sleeps and wakes), and answers the rest. Anki answers
the same first cards (from the reader's reviews.log); the deck list counts after
leaving and the cards answered after reopening, in order, must be Anki's (siblings
are also buried while the queue is built, as Anki does). Also: cards exported buried
come back the next day.

    python tools/test_bury.py      (Anki oracle venv; simulator_x4_pro built)
    SIM_BUTTONS=1 SIM_BIN=firmware/.pio/build/simulator_x3/program python tools/test_bury.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The simulator reads the time in UTC (no time zone is set on it); Anki here must count
# days in the same zone, or the two disagree from the day's start hour to that hour UTC.
os.environ["TZ"] = "UTC"
time.tzset()

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from x4proanki.exporter import export_decks  # noqa: E402

FW = Path(__file__).resolve().parents[1] / "firmware"
BUTTONS = bool(os.environ.get("SIM_BUTTONS"))
GOOD, UNDO, LEAVE = "TAP:410,760", "TAP:180,760", "TAP:30,72"  # LEAVE: the header's back arrow
if BUTTONS:
    GOOD, UNDO, LEAVE = "RIGHT", "ENTER", "BACK UP ENTER"  # Menu, up to its last item: Leave deck


# Card states for a note's two cards: a review due today, a new card, an intraday
# learning card due now, an interday learning card due today.
CASES = {
    # name: (bury new, bury reviews, bury interday learning), notes (front, back)
    "A new+review": ((True, True, False), [("rev", "rev"), ("rev", "rev"), ("new", "new"), ("new", "new")]),
    "B new only": ((True, False, False), [("rev", "new"), ("rev", "new"), ("new", "new")]),
    "C review only": ((False, True, False), [("learn", "rev"), ("rev", "rev"), ("new", "new")]),
    "D interday only": ((False, False, True), [("day", "day"), ("rev", "day"), ("new", "new")]),
    "E none": ((False, False, False), [("rev", "rev"), ("new", "new")]),
}


def build(tmp: str, case: str) -> tuple[str, object]:
    import time

    from anki.collection import Collection

    (bury_new, bury_rev, bury_day), notes = CASES[case]
    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("Q")
    conf = col.decks.config_dict_for_deck_id(did)
    conf["new"]["bury"], conf["rev"]["bury"], conf["buryInterdayLearning"] = bury_new, bury_rev, bury_day
    conf["new"]["perDay"], conf["rev"]["perDay"] = 100, 500
    col.decks.update_config(conf)
    m = col.models.by_name("Basic (and reversed card)")
    today, now = col.sched.today, int(time.time())
    for i, states in enumerate(notes):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"f{i}", f"b{i}"
        col.add_note(n, did)
        for card in sorted(n.cards(), key=lambda c: c.ord):
            k = 2 * i + card.ord
            state = states[card.ord]
            if state == "rev":
                col.db.execute("update cards set type=2, queue=2, ivl=3, factor=2500, reps=3, due=?, mod=? "
                               "where id=?", today - 1, 1_700_000_000 + 7919 * k, card.id)
            elif state == "learn":
                col.db.execute("update cards set type=1, queue=1, ivl=0, factor=2500, reps=1, left=1001, due=? "
                               "where id=?", now - 60, card.id)
            elif state == "day":
                col.db.execute("update cards set type=1, queue=3, ivl=0, factor=2500, reps=1, left=1001, due=?, "
                               "mod=? where id=?", today - 1, 1_700_000_000 + 7919 * k, card.id)
    col.decks.select(did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"))
    return sd, col


def label(card) -> str:
    note = card.note()
    return note["Front"] if card.ord == 0 else note["Back"]


def anki_after(tmp: str, col, answered: list[int]) -> tuple[tuple[int, int, int], list[str]]:
    """Anki: the cards the reader answered first (Good), then the deck is left and
    opened again (the collection reopened: the study queue is built again, as on the
    reader); the deck list's counts then and the cards the rest of the session shows."""
    from anki.collection import Collection
    from anki.scheduler_pb2 import CardAnswer

    def good(card) -> None:
        states = col._backend.get_scheduling_states(card.id)
        col.sched.answer_card(col.sched.build_answer(card=card, states=states, rating=CardAnswer.GOOD))

    for cid in answered:
        card = col.get_card(cid)
        card.start_timer()
        good(card)
    col.close()
    col = Collection(os.path.join(tmp, "c.anki2"))
    node = next(n for n in col.sched.deck_due_tree().children if n.name == "Q")
    counts = (node.new_count, node.learn_count, node.review_count)
    after = []
    while (card := col.sched.getCard()) is not None:
        after.append(label(card))
        good(card)
    col.close()
    return counts, after


def logged_answers(sd: str) -> list[int]:
    """The cards the reader answered, in order, without the undone answers."""
    path = os.path.join(sd, "anki", "reviews.log")
    lines = [ln.split(",") for ln in open(path).read().splitlines()] if os.path.exists(path) else []
    undone = {int(p[2]) for p in lines if p[0] == "U"}
    return [int(p[3]) for p in lines if p[0] == "A" and int(p[2]) not in undone]


def learning_order_only(sd: str, n_first: int, got_after: list[str], want_after: list[str]) -> bool:
    """True when the reader's cards after the first answers differ from Anki's only in
    the order of intraday learning cards shown again, and the reader showed those by
    their due times (from its own log). Anki adds a fuzz to learning due times (rslib
    scheduler/answering/learning.rs learning_ivl_with_fuzz, seeded by card id and reps,
    so the same on the reader); Anki here answers everything at once while the reader
    answers seconds apart and is put to sleep in between, so two learning cards due
    within those seconds of each other may come in either order."""
    if sorted(got_after) != sorted(want_after):
        return False
    i = next(k for k, (g, w) in enumerate(zip(got_after, want_after)) if g != w)
    path = os.path.join(sd, "anki", "reviews.log")
    lines = [ln.split(",") for ln in open(path).read().splitlines()]
    undone = {int(p[2]) for p in lines if p[0] == "U"}
    log = [(int(p[3]), int(p[8]), int(p[9])) for p in lines if p[0] == "A" and int(p[2]) not in undone]
    dues = []
    for k in range(n_first + i, len(log)):
        before = [e for e in log[:k] if e[0] == log[k][0]]
        if not before or before[-1][1] != 1:  # not shown again as an intraday learning card
            return False
        dues.append(before[-1][2])
    return dues == sorted(dues)


def reader(sd: str, steps: list[str]) -> list[str]:
    t, keys = 2500, []
    for s in " ".join(steps).split():
        keys.append(f"{t}:{s}")
        t += 900
    keys.append(f"{t + 1500}:QUIT")
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=";".join(keys))
    sim = os.environ.get("SIM_BIN") or str(FW / ".pio/build/simulator_x4_pro/program")
    r = subprocess.run([sim], cwd=FW, env=env, capture_output=True, text=True, timeout=300)
    return [line.split("SCREEN:", 1)[1].strip() for line in (r.stdout + r.stderr).splitlines() if "SCREEN:" in line]


def questions(screens: list[str]) -> list[str]:
    """The questions shown in deck Q, each once ("100% | Q | n l r | <question> | ...")."""
    shown = []
    for s in screens:
        parts = [p.strip() for p in s.split("|")]
        if len(parts) > 4 and parts[1] == "Q" and parts[3][:1] in "fb" and (not shown or shown[-1] != parts[3]):
            shown.append(parts[3])
    return shown


def deck_counts(screens: list[str]) -> list[tuple[int, int, int]]:
    """The deck list's counts of Q ("... | Q | 2  0  3 | ..."), each time it is shown."""
    out = []
    for s in screens:
        parts = [p.strip() for p in s.split("|")]
        if "miniAnki" in parts and "Q" in parts:
            out.append(tuple(int(x) for x in parts[parts.index("Q") + 1].split()))
    return out


def main() -> int:
    ok = True
    for case in CASES:
        # Answers (G Good, U Undo), the deck left and opened again, then the rest Good.
        for steps in ("G", "GG", "GGG", "GU", "GGU"):
            ok &= check_case(case, steps, leave=[LEAVE, "ENTER"])
    # Asleep after the first answers: a new simulator run starts the reader afresh
    # (state read from the SD card), and waking reopens the deck.
    for case in CASES:
        ok &= check_case(case, "GG", leave=["SLEEP"], restart=True)
    ok &= parent_limit()
    ok &= unbury_next_day()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


def check_case(case: str, steps: str, leave: list[str], restart: bool = False) -> bool:
    import shutil

    with tempfile.TemporaryDirectory() as tmp:
        sd, col = build(tmp, case)
        names = {c: label(col.get_card(c)) for c in col.find_cards('"deck:Q"')}
        taps = [{"G": f"{GOOD} {GOOD}", "U": UNDO}[a] for a in steps]
        first = ["ENTER", "ENTER"] + taps
        # Which cards the reader answers first: a trial run on a copy of the SD card.
        trial = os.path.join(tmp, "trial")
        shutil.copytree(sd, trial)
        reader(trial, first)
        answered = logged_answers(trial)
        want_counts, want_after = anki_after(tmp, col, answered)
        rest = [f"{GOOD} {GOOD}"] * len(want_after)
        if restart:
            screens = reader(sd, first + leave)
            screens += reader(sd, rest)  # a run that ended asleep starts woken, in the deck
        else:
            screens = reader(sd, first + leave + rest)
        got = logged_answers(sd)
        got_first, got_after = got[: len(answered)], [names[c] for c in got[len(answered):]]
        counts = deck_counts(screens)
        same_order = got_after == want_after or learning_order_only(sd, len(answered), got_after, want_after)
        good = got_first == answered and same_order and (restart or counts[1:2] == [want_counts])
        how = "asleep and woken" if restart else "left and opened again"
        print(("ok   " if good else "FAIL ") + f"{case} {steps}, {how}: first {[names[c] for c in answered]}; "
              f"then {got_after} (Anki {want_after})" + ("" if restart else
              f"; deck list {counts[1:2]} (Anki {want_counts})"))
        return good


def parent_limit() -> bool:
    """A subdeck whose list (its own limit) loses a card to gathering-time burying is
    read again while its parent still has limit left at that point, even when a later
    subdeck uses the rest of the parent's limit: P (review limit 3) has d (limit 2:
    d1, d2, d3 due in that order, d2's note with an intraday learning card gathered
    first) and e (e1, e2 due later). Anki takes d1, d3, e1."""
    import time

    from anki.collection import Collection
    from anki.scheduler_pb2 import CardAnswer

    with tempfile.TemporaryDirectory() as tmp:
        col = Collection(os.path.join(tmp, "c.anki2"))
        col.db.execute("update col set crt = crt - 10 * 86400")
        col.close()
        col = Collection(os.path.join(tmp, "c.anki2"))
        today, now = col.sched.today, int(time.time())
        m = col.models.by_name("Basic (and reversed card)")
        decks = {}
        for name, limit in (("P", 3), ("P::d", 2), ("P::e", 10)):
            did = col.decks.id(name)
            conf = col.decks.add_config_returning_id(name)
            c = col.decks.get_config(conf)
            c["rev"]["perDay"], c["new"]["perDay"], c["rev"]["bury"] = limit, 0, True
            col.decks.update_config(c)
            deck = col.decks.get(did)
            deck["conf"] = conf
            col.decks.save(deck)
            decks[name] = did
        cards = {}
        for i, (deck, due) in enumerate((("P::d", 3), ("P::d", 3), ("P::d", 2), ("P::e", 1), ("P::e", 0))):
            n = col.new_note(m)
            n["Front"], n["Back"] = f"f{i}", f"b{i}"
            col.add_note(n, decks[deck])
            front, back = sorted(n.cards(), key=lambda c: c.ord)
            col.db.execute("update cards set type=2, queue=2, ivl=3, factor=2500, reps=3, due=?, mod=? where id=?",
                           today - due, 1_700_000_000 + i, front.id)
            if i == 1:  # d2: its note's other card is intraday learning, gathered first
                col.db.execute("update cards set type=1, queue=1, ivl=0, factor=2500, reps=1, left=1001, due=? "
                               "where id=?", now - 60, back.id)
            else:
                col.db.execute("update cards set queue=-1 where id=?", back.id)  # out of the way: suspended
            cards[f"f{i}"] = front.id
        col.decks.select(decks["P"])
        sd = os.path.join(tmp, "sd")
        export_decks(col, [decks["P"]], sd, os.path.join(tmp, "state"))
        want = []
        while (card := col.sched.getCard()) is not None:
            want.append(label(card))
            card.start_timer()
            states = col._backend.get_scheduling_states(card.id)
            col.sched.answer_card(col.sched.build_answer(card=card, states=states, rating=CardAnswer.GOOD))
        names = {c: label(col.get_card(c)) for c in col.find_cards('"deck:P"')}
        col.close()
        reader(sd, ["ENTER", "ENTER"] + [f"{GOOD} {GOOD}"] * len(want))
        got = [names[c] for c in logged_answers(sd)]
        good = got == want and "f2" in want
        print(("ok   " if good else "FAIL ") + f"parent limit, subdeck short by a buried card: {got} (Anki {want})")
        return good


def unbury_next_day() -> bool:
    """Cards exported buried come back the day after the export, as Anki unburies
    them at the day rollover (rslib/src/scheduler/bury_and_suspend.rs)."""
    import json
    import time

    from anki.collection import Collection

    with tempfile.TemporaryDirectory() as tmp:
        # A collection ten days old: its day numbers (and the export's day) stay positive.
        col = Collection(os.path.join(tmp, "c.anki2"))
        col.db.execute("update col set crt = crt - 10 * 86400")
        col.close()
        col = Collection(os.path.join(tmp, "c.anki2"))
        did = col.decks.id("Q")
        m = col.models.by_name("Basic (and reversed card)")
        today, now = col.sched.today, int(time.time())
        for i in range(3):
            n = col.new_note(m)
            n["Front"], n["Back"] = f"f{i}", f"b{i}"
            col.add_note(n, did)
        cards = {label(col.get_card(c)): c for c in col.find_cards('"deck:Q"')}
        # Note 0: two reviews, b0 buried by a sibling (-2). Note 1: f1 a learning card
        # buried by hand (-3), b1 new. Note 2: f2 new buried (-2), b2 new.
        for name in ("f0", "b0"):
            col.db.execute("update cards set type=2, queue=2, ivl=3, factor=2500, reps=3, due=? where id=?",
                           today - 1, cards[name])
        col.db.execute("update cards set queue=-2 where id=?", cards["b0"])
        col.db.execute("update cards set type=1, queue=-3, ivl=0, factor=2500, reps=1, left=1001, due=? where id=?",
                       now - 60, cards["f1"])
        col.db.execute("update cards set queue=-2 where id=?", cards["f2"])
        col.set_config("lastUnburied", today)  # buried today: Anki keeps them buried until tomorrow
        col.decks.select(did)
        sd = os.path.join(tmp, "sd")
        export_decks(col, [did], sd, os.path.join(tmp, "state"))
        # The day the deck's files were made: yesterday, so on the reader today is the next day.
        path = os.path.join(sd, "anki", "export.json")
        doc = json.load(open(path))
        doc["today"] -= 1
        for d in doc["decks"]:
            d["day"] -= 1
        json.dump(doc, open(path, "w"))
        # Anki on the next day: lastUnburied before today, so opening the collection unburies.
        col.set_config("lastUnburied", today - 1)
        col.close()
        col = Collection(os.path.join(tmp, "c.anki2"))
        assert col.sched.today == today  # reading today unburies (sched_timing_today)
        node = next(n for n in col.sched.deck_due_tree().children if n.name == "Q")
        want_counts = (node.new_count, node.learn_count, node.review_count)
        queues = dict(col.db.all("select id, queue from cards"))
        restored = all(queues[cards[c]] >= 0 for c in ("b0", "f1", "f2"))
        col.close()
        screens = reader(sd, ["ENTER"])
        counts = deck_counts(screens)
        good = restored and counts[:1] == [want_counts]
        print(("ok   " if good else "FAIL ") + f"exported buried, the next day: deck list {counts[:1]} "
              f"(Anki {want_counts}, unburied in Anki: {restored})")
        return good


if __name__ == "__main__":
    sys.exit(main())
