"""New and missed practice: Undo takes back an Again or a Good, and a round left
halfway (Home/Leave, sleep, restart) goes on with only the Again and unseen cards.
A finished round starts over with every mistake; a new day clears it all.

    python tools/test_practice_resume.py      (Anki oracle venv; simulator_x4_pro built)
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_queue_order as q  # noqa: E402
from test_practice import AGAIN, BUTTONS, GOOD, MENU, UNDO, open_row, run, text_bands  # noqa: E402

FW = q.FW
ok = True


def check(cond: bool, msg: str, seen) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def practice(screen: str) -> tuple[int, str] | None:
    """(cards left, question) on a practice card screen."""
    parts = [p.strip() for p in screen.split("|")]
    for i, p in enumerate(parts[:-1]):
        m = re.fullmatch(r"(\d+) left", p)
        if m:
            return int(m.group(1)), parts[i + 1]
    return None


def cards(shown: list[str]) -> list[tuple[int, str]]:
    """Practice screens in order, one entry per change."""
    out = []
    for s in shown:
        p = practice(s)
        if p and (not out or out[-1] != p):
            out.append(p)
    return out


def main() -> int:
    tmp = tempfile.mkdtemp()
    sd, _, _ = q.build(tmp, 0, 0, "")
    state = Path(sd) / "anki" / "state.json"
    # Three mistakes: Again on the first three cards, then leave by the menu (its last item).
    shown = run(sd, ["ENTER", "ENTER"] + [AGAIN, AGAIN] * 3 + [MENU, "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"],
                "practice_resume_decks")
    check(bool(shown) and "New and missed" in shown[-1], "three Again answers make today's mistakes", shown[-1:])
    rows = [band for band in text_bands(str(FW / "qa-shots/practice_resume_decks.bmp")) if band[1] < 700]
    # From wherever the reader starts (Home, the deck list or the round): Home, Anki, the row.
    open_round = ["HOME", "ENTER", open_row((rows[-1][0] + rows[-1][1]) // 2)]

    # Undo of an Again: the card is back, on its answer side, with the count as before.
    seen = cards(run(sd, open_round + [AGAIN, AGAIN, UNDO]))
    check(len(seen) >= 3 and seen[0][0] == 3 and seen[-1] == seen[0] and seen[1][1] != seen[0][1],
          "Undo of an Again shows that card again (3 left)", seen)
    first = seen[0][1]
    # Undo of a Good: the card is back and counts again; then Good on the answer side
    # it returned to (one tap) takes it out.
    seen = cards(run(sd, open_round + [AGAIN, GOOD, UNDO, GOOD]))
    check(len(seen) >= 4 and seen[1][0] == 2 and seen[2] == (3, first) and seen[3][0] == 2,
          "Undo of a Good shows that card again (2 left -> 3 left), Good takes it out again", seen)
    # That Good was saved: reopening leaves the card out.
    seen = cards(run(sd, open_round))
    check(seen and seen[-1][0] == 2 and seen[-1][1] != first, f"reopened round leaves out {first} (2 left)", seen)
    data = json.loads(state.read_text())
    practiced = sum(len(d.get("practiced", [])) for d in data["decks"])
    check(practiced == 1, "state.json keeps one practiced card", data)

    # Again on the second card, then Home: it stays in the round.
    seen = cards(run(sd, open_round + [AGAIN, AGAIN, "HOME"]))
    seen = cards(run(sd, open_round))
    check(seen and seen[-1][0] == 2 and first not in {c for _, c in seen}, "after Home: 2 left, no Good card", seen)

    # Good on the next card, then sleep: waking shows the round without it.
    seen = cards(run(sd, open_round + [AGAIN, GOOD, "SLEEP"]))
    asleep_on = seen[-1]
    check(asleep_on[0] == 1, "one card left before sleep", seen)
    shown = run(sd, ["SLEEP"])  # wakes into the round
    seen = cards(shown)
    check(seen and seen[-1] == asleep_on, f"waking shows {asleep_on}", seen)
    if BUTTONS:  # the rest goes Home from inside a round: button boards have no Home key
        print("skip restart, round end and new day: no Home key on button boards")
        print("PASS" if ok else "FAILED")
        return 0 if ok else 1
    # A restart (the run above ended in the round without sleeping) reopens it: the same.
    # (The pauses let the round open before HOME.)
    shown = run(sd, ["PAUSE", "PAUSE", "HOME"])
    seen = cards(shown)
    check(seen and seen[0] == asleep_on and "Anki" in shown[-1] and "left" not in shown[-1],
          f"after a restart the round still has only {asleep_on}", shown[-3:])

    # Finish the round; Undo on the end screen brings the last card back.
    shown = run(sd, open_round + [AGAIN, GOOD, UNDO])
    done = [i for i, line in enumerate(shown) if "Practice round finished" in line]
    seen = cards(shown[done[0]:] if done else [])
    check(done and seen and seen[-1] == asleep_on, "the round finishes; Undo there shows the last card again",
          shown[-3:])
    # Finish it and Exit: reopening starts over with every mistake.
    shown = run(sd, open_round + [AGAIN, GOOD, GOOD])
    check(bool(shown) and "New and missed" in shown[-1], "finished, Exit goes to the deck list", shown[-2:])
    seen = cards(run(sd, open_round))
    check(seen and seen[0][0] == 3, "a finished round starts over with all 3", seen)

    # A new day (the state's day set back): practice marks and mistakes are gone.
    cards(run(sd, open_round + [AGAIN, GOOD, "HOME"]))
    data = json.loads(state.read_text())
    check(sum(len(d.get("practiced", [])) for d in data["decks"]) == 1, "one practiced before the new day", data)
    # The collection's creation two days earlier: today is after the state's day. (One day is
    # not enough: the simulator's clock is UTC and the export's creation time is local.)
    export = Path(sd) / "anki" / "export.json"
    exp = json.loads(export.read_text())
    exp["crt"] -= 2 * 86400
    export.write_text(json.dumps(exp))
    shown = run(sd, ["ENTER"])
    data = json.loads(state.read_text())
    gone = all(not d.get("practiced") and not d["mistakes"] for d in data["decks"])
    check(gone and "New and missed" not in shown[-1], "a new day clears mistakes and practice marks", data)
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
