"""Waking from sleep shows the card that was on screen: an Again card that came due
while the reader slept waits for the next answer.

    python tools/test_wake.py      (Anki oracle venv; simulator_x4_pro built; ~2 min)
"""

from __future__ import annotations

import re
import sys
import tempfile
import time

import test_queue_order as q
from test_practice import AGAIN, run

ok = True


def check(cond: bool, msg: str, seen) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def card(screen: str) -> str:
    """The question on a review screen: the field after the "new learn review" counts."""
    parts = [p.strip() for p in screen.split("|")]
    i = next(i for i, p in enumerate(parts) if re.fullmatch(r"\d+ \d+ \d+", p))
    return parts[i + 1]


def main() -> int:
    tmp = tempfile.mkdtemp()
    sd, _, _ = q.build(tmp, 0, 0, "")
    # Again on the first card (due again in 1 minute); sleep on the next one.
    shown = run(sd, ["ENTER", "ENTER", AGAIN, AGAIN, "SLEEP"])
    again, before = card(shown[-4]), card(shown[-1])
    check("SLEEPING" in shown[-1] and again != before, f"asleep on {before} after Again on {again}", shown[-5:])
    time.sleep(65)  # the Again card is due now
    # Each run ends asleep, so the next one wakes into the deck.
    for nth in ("first", "second"):
        shown = run(sd, ["SLEEP"])
        check(card(shown[-2]) == before, f"waking ({nth} time) shows {before} again", shown[-2:-1])
    shown = run(sd, [AGAIN, AGAIN])
    check(card(shown[-1]) == again, f"after answering it, the due Again card {again} comes", shown[-3:])
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
