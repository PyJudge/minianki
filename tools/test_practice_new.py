"""New and missed: practice takes today's mistakes plus the new cards studied today
(in Anki before the export, or on the reader), each once; new cards never answered
stay out, and an undone answer takes its card out again. The deck list Menu's
"Shuffle new & missed" is kept on the reader and shuffles each round.

    python tools/test_practice_new.py      (Anki oracle venv; simulator_x4_pro built)
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from test_practice import AGAIN, BUTTONS, DECK_MENU, GOOD, MENU, UNDO, run  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402

LEAVE = [MENU, "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"]  # the review menu's last item (after an Undo)
SHUFFLE = [DECK_MENU, "DOWN", "DOWN", "DOWN", "ENTER"]          # the deck list menu's 4th item
ALL_DECKS = ["HOME", "ENTER", "DOWN", "ENTER"]             # Home, miniAnki, the All decks row
ok = True


def check(cond: bool, msg: str, seen) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def build(tmp: str) -> str:
    """Eight new cards n0..n7; in Anki n0 studied (Easy) and n1 missed then studied (Again, Easy)."""
    from anki.collection import Collection
    from anki.scheduler_pb2 import CardAnswer

    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("N")
    m = col.models.by_name("Basic")
    for i in range(8):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"n{i}", f"back{i}"
        col.add_note(n, did)
    cards = {col.get_card(c).note()["Front"]: c for c in col.find_cards('"deck:N"')}

    def answer(front: str, rating) -> None:
        card = col.get_card(cards[front])
        card.start_timer()
        states = col._backend.get_scheduling_states(card.id)
        col.sched.answer_card(col.sched.build_answer(card=card, states=states, rating=rating))

    answer("n0", CardAnswer.EASY)
    answer("n1", CardAnswer.AGAIN)
    answer("n1", CardAnswer.EASY)
    col.decks.select(did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"))
    col.close()
    return sd


def practice_round(sd: str, before: list[str]) -> list[str]:
    """The questions of one All decks round, Good on each (reveal, then Good)."""
    shown = run(sd, before + ALL_DECKS + [GOOD, GOOD] * 5)  # five cards: ends on the round's end screen
    order = []
    for s in shown:
        parts = [p.strip() for p in s.split("|")]
        for i, p in enumerate(parts[:-1]):
            if re.fullmatch(r"\d+ left", p) and parts[i + 1] not in order and re.fullmatch(r"n\d", parts[i + 1]):
                order.append(parts[i + 1])
    if not shown or "Practice round finished" not in shown[-1]:
        order.append("(round not finished)")
    return order


def main() -> int:
    tmp = tempfile.mkdtemp()
    sd = build(tmp)
    deck = json.loads((Path(sd) / "anki" / "state.json").read_text())["decks"][0]
    check(len(deck["mistakes"]) == 2, "the export's state.json lists Anki's mistake (n1) and its studied new card "
          "(n0) once each", deck)
    check("mistakes" not in json.loads((Path(sd) / "anki" / "export.json").read_text())["decks"][0],
          "export.json holds nothing of today", None)

    # On the reader: Good on the new cards n2..n5, then Undo the last one and leave.
    shown = run(sd, ["ENTER", "ENTER"] + [GOOD, GOOD] * 4 + [UNDO] + LEAVE)
    check(bool(shown) and "New and missed" in shown[-1], "the deck list shows New and missed", shown[-1:])
    want = ["n1", "n0", "n2", "n3", "n4"]
    order = practice_round(sd, [])
    check(order == want, "the round: Anki's mistake, Anki's new card, the reader's new cards (n1 once; "
          "n5 undone, n6 and n7 never studied, left out)", order)

    # Shuffle on: kept in the reader's prefs, shown in the Menu after a restart.
    run(sd, ["HOME", "ENTER"] + SHUFFLE)
    prefs = json.loads((Path(sd) / ".crosspoint" / "anki.json").read_text())
    check(prefs.get("practice_shuffle") is True, "Shuffle On is saved", prefs)
    shown = run(sd, ["HOME", "ENTER", DECK_MENU])
    check(bool(shown) and "Shuffle new & missed: On" in shown[-1], "the Menu shows it On after a restart",
          shown[-1:])
    # These steps go Home from inside a round: button boards have no Home key (Menu > Leave).
    if BUTTONS:
        print("skip waking, shuffled rounds and Shuffle off: no Home key on button boards")
    else:
        # Waking from sleep still shows the card that was on screen first.
        def on_card(shown: list[str]) -> str:
            cards = [m.group(1) for s in shown for m in [re.search(r"\d+ left \| (n\d)", s)] if m]
            return cards[-1] if cards else ""
        asleep = on_card(run(sd, ALL_DECKS + [GOOD, AGAIN, GOOD, "SLEEP"]))  # on the second card
        woke = on_card(run(sd, ["SLEEP"]))
        check(asleep and woke == asleep, f"shuffled: waking shows {asleep} again", woke)
        orders = [practice_round(sd, []) for _ in range(2)]
        check(all(sorted(o) == sorted(want) for o in orders) and any(o != want for o in orders),
              "shuffled rounds have every card once, in another order", orders)

        # Shuffle off again: the first order.
        shown = run(sd, ["HOME", "ENTER"] + SHUFFLE)
        prefs = json.loads((Path(sd) / ".crosspoint" / "anki.json").read_text())
        check(prefs.get("practice_shuffle") is False, "Shuffle Off is saved", (prefs, shown[-4:]))
        order = practice_round(sd, [])
        check(order == want, "unshuffled again", order)

    # A new card answered Again twice joins the list once (a fresh export): n2 Again,
    # n3..n7 Good, then n2 (the learning card due first) Again again: another card comes next.
    fresh = build(tempfile.mkdtemp())
    shown = run(fresh, ["ENTER", "ENTER", GOOD, AGAIN] + [GOOD, GOOD] * 5 + [GOOD, AGAIN])
    added = json.loads((Path(fresh) / "anki" / "state.json").read_text())["decks"][0]["mistakes"]
    check(len(added) == 8 and len(set(added)) == 8, "n0, n1 from Anki and n2..n7 (n2 Again twice) once each",
          added)
    cards = []
    for line in shown:
        m = re.search(r"\| (n\d) \|", line)
        if m and (not cards or cards[-1] != m.group(1)):
            cards.append(m.group(1))
    check(cards[:7] == ["n2", "n3", "n4", "n5", "n6", "n7", "n2"] and len(cards) == 8,
          "after the second Again on n2, another card comes next", cards)
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
