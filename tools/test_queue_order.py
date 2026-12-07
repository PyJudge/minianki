"""The reader shows cards in the order Anki's own study queue has them, for each
New/review and Interday learning/review order of the deck options, also after
Undo and Delete note.

Builds a collection with two-card notes (new cards), overdue reviews due on the
same days (fnvhash order), interday learning cards and intraday learning cards
(answered and never answered, due and not yet due), exports it, then plays the
same answers (Good), Undos and note deletions in Anki and in the X4 Pro
simulator and compares the questions shown, and the reader's log lines (A/D/U).

    python tools/test_queue_order.py      (Anki oracle venv; simulator_x4_pro built)
"""

from __future__ import annotations

import os
import shutil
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
from x4proanki.merger import merge_log  # noqa: E402

FW = Path(__file__).resolve().parents[1] / "firmware"
GOOD, UNDO, MENU, DELETE = "TAP:410,760", "TAP:180,760", "TAP:68,760", "TAP:240,400"
if os.environ.get("SIM_BUTTONS"):  # button-only boards (X3, X4, X4C): SIM_BUTTONS=1 SIM_BIN=...
    GOOD, UNDO, MENU, DELETE = "RIGHT", "ENTER", "BACK", "DOWN DOWN ENTER"


def label(card) -> str:
    note = card.note()
    return note["Front"] if card.ord == 0 else note["Back"]


def build(tmp: str, new_mix: int, day_mix: int, actions: str):
    """Collection + export; returns the SD folder and the questions Anki shows."""
    import time

    from anki.collection import Collection
    from anki.scheduler_pb2 import CardAnswer

    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("Q")
    conf = col.decks.config_dict_for_deck_id(did)
    conf["newMix"], conf["interdayLearningMix"] = new_mix, day_mix
    conf["new"]["perDay"], conf["rev"]["perDay"] = 100, 500
    col.decks.update_config(conf)
    m = col.models.by_name("Basic (and reversed card)")
    for i in range(12):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"f{i}", f"b{i}"
        col.add_note(n, did)
    cids = sorted(col.find_cards('"deck:Q"'))
    today, now = col.sched.today, int(time.time())
    # 8 reviews over 3 overdue days (same-day ties order by fnvhash(id, mod)),
    # 4 interday learning cards, 3 intraday learning cards: answered and due,
    # never answered and due (comes after answered ones), answered but due later
    # (must not hold back the due one); the rest stay new.
    for k, cid in enumerate(cids[:8]):
        col.db.execute("update cards set type=2, queue=2, ivl=3, factor=2500, reps=3, due=?, mod=? where id=?",
                       today - 1 - k % 3, 1_700_000_000 + 7919 * k, cid)
    for k, cid in enumerate(cids[8:12]):
        col.db.execute("update cards set type=1, queue=3, ivl=0, factor=2500, reps=1, left=1001, due=?, mod=? "
                       "where id=?", today - 1 - k % 2, 1_700_000_000 + 104729 * k, cid)
    for cid, reps, due in zip(cids[12:15], (2, 0, 1), (now - 300, now - 600, now + 900)):
        col.db.execute("update cards set type=1, queue=1, ivl=0, factor=2500, reps=?, left=1001, due=? where id=?",
                       reps, due, cid)
    col.decks.select(did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"))
    # The collection as exported: the reader's log is merged into this copy.
    col.close()
    shutil.copy(os.path.join(tmp, "c.anki2"), os.path.join(tmp, "exported.anki2"))
    col = Collection(os.path.join(tmp, "c.anki2"))
    shown = []
    card = col.sched.getCard()
    for a in actions:
        if card is None:
            break
        shown.append(label(card))
        if a == "G":
            states = col._backend.get_scheduling_states(card.id)
            col.sched.answer_card(col.sched.build_answer(card=card, states=states, rating=CardAnswer.GOOD))
        elif a == "U":
            col.undo()
        elif a == "D":
            col.remove_notes([card.nid])
        card = col.sched.getCard()
    if card is not None:
        shown.append(label(card))
    result = outcome(col)
    col.close()
    return sd, shown, result


def outcome(col) -> tuple:
    """The notes kept and each card's number of reviews."""
    notes = sorted(col.db.list("select id from notes"))
    reviews = sorted(col.db.all("select cid, count() from revlog group by cid"))
    return notes, reviews


def merged_on_pc(tmp: str, sd: str) -> tuple:
    """The reader's log merged into the exported collection, as the add-on's Sync does."""
    from anki.collection import Collection

    col = Collection(os.path.join(tmp, "exported.anki2"))
    merge_log(col, sd, os.path.join(tmp, "state"))
    result = outcome(col)
    col.close()
    return result


def shown_on_reader(sd: str, actions: str) -> list[str]:
    # Undo returns to the screen the card was answered on (here always its answer
    # side, also after several Undos), so the Good after an Undo rates it with one tap.
    # An undone deletion returns to the question it was deleted from.
    taps, done, after_undo = [], [], False
    for a in actions:
        taps += {"G": [GOOD] if after_undo else [GOOD, GOOD], "U": [UNDO], "D": [MENU, DELETE]}[a]
        after_undo = a == "U" and done.pop() == "G"
        if a != "U":
            done.append(a)
    t, keys = 2500, []
    for s in " ".join(["ENTER", "ENTER"] + taps).split():
        keys.append(f"{t}:{s}")
        t += 700
    keys.append(f"{t + 1500}:QUIT")
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=";".join(keys))
    sim = os.environ.get("SIM_BIN") or str(FW / ".pio/build/simulator_x4_pro/program")
    r = subprocess.run([sim], cwd=FW, env=env, capture_output=True, text=True, timeout=300)
    shown = []
    for line in (r.stdout + r.stderr).splitlines():
        if "SCREEN:" not in line:
            continue
        parts = [p.strip() for p in line.split("SCREEN:", 1)[1].split("|")]
        # Card screens: "100% | Q | n l r | <question> | ..." (the answer side starts
        # with the question too)
        if len(parts) > 4 and parts[1] == "Q" and (not shown or shown[-1] != parts[3]):
            shown.append(parts[3])
    return shown


CASES = [(n, d, "G" * 18) for n in (0, 1, 2) for d in (0, 1, 2)] + [
    (0, 0, "GGUGGGUUGGGG"),   # Undo keeps the rest of the queue in order
    (2, 0, "GGGUGGUGGG"),
    (0, 0, "GDGGDGGG"),       # Delete note: the queue is built again
    (0, 0, "GDUGGGG"),        # Undo of a deletion: the note's cards come back
    (0, 0, "GGDUUGGGG"),      # then Undo of the answer before it (queues built again)
    (2, 0, "GDUDGGUGG"),
]


def main() -> int:
    ok = True
    for new_mix, day_mix, actions in CASES:
        tmp = tempfile.mkdtemp()
        sd, expected, anki_result = build(tmp, new_mix, day_mix, actions)
        shown = shown_on_reader(sd, actions)[: len(expected)]
        same = shown == expected
        # The reader's log: an A line per Good, a D line per deletion, a U line per Undo.
        log = open(os.path.join(sd, "anki", "reviews.log")).read().splitlines()
        kinds = "".join(sorted(line[0] for line in log))
        want = "".join(sorted(actions.replace("G", "A")))
        same &= kinds == want
        if kinds != want:
            print("   log lines:", kinds, "want", want)
        # Merged into Anki: the same notes kept and the same reviews as Anki's own study.
        merged = merged_on_pc(tmp, sd) == anki_result
        same &= merged
        if not merged:
            print("   merged into Anki differs from Anki's own result")
        ok &= same
        print(f"new_mix={new_mix} interday_mix={day_mix} {actions}: {len(expected)} questions, same={same}")
        if not same:
            print("   anki  :", " ".join(expected))
            print("   reader:", " ".join(shown))
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
