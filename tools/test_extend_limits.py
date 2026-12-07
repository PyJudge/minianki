"""Custom study "increase today's limit": Anki lowers the deck's studied-today count
by the extra cards (rslib/src/decks/stats.rs extend_limits), so the count can be
negative. The reader once read it as unsigned (-10 became 65526) and showed no
cards. Checks the deck list counts against Anki's after extending the new and the
review limit, and that an answer and its Undo bring the count back to the negative
value in state.json.

    python tools/test_extend_limits.py      (Anki oracle venv; simulator_x4_pro built)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bury import GOOD, UNDO, deck_counts, reader  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402


def build(tmp: str, new_extra: int, review_extra: int) -> tuple[str, tuple[int, int, int], dict]:
    from anki.collection import Collection

    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("Q")
    conf = col.decks.config_dict_for_deck_id(did)
    conf["new"]["perDay"], conf["rev"]["perDay"] = 20, 20
    col.decks.update_config(conf)
    m = col.models.by_name("Basic")
    for i in range(60):
        n = col.new_note(m)
        n["Front"] = f"q{i}"
        col.add_note(n, did)
    today = col.sched.today
    for cid in sorted(col.find_cards('"deck:Q"'))[:30]:  # half reviews due, half new
        col.db.execute("update cards set type=2, queue=2, ivl=3, factor=2500, reps=3, due=? where id=?",
                       today - 1, cid)
    col.decks.select(did)
    col.sched.extend_limits(new_extra, review_extra)
    node = next(n for n in col.sched.deck_due_tree().children if n.name == "Q")
    want = (node.new_count, node.learn_count, node.review_count)
    deck = col.decks.get(did)
    done = {"new": deck["newToday"][1], "rev": deck["revToday"][1]}
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"))
    col.close()
    return sd, want, done


def studied_reviews(sd: str) -> int | None:
    """Reviews studied today in the reader's state.json (None: nothing answered yet)."""
    path = os.path.join(sd, "anki", "state.json")
    return json.load(open(path))["decks"][0]["rev"] if os.path.exists(path) else None


def main() -> int:
    ok = True
    for new_extra, review_extra in ((10, 0), (0, 10), (10, 10), (0, 0)):
        with tempfile.TemporaryDirectory() as tmp:
            sd, want, done = build(tmp, new_extra, review_extra)
            counts = deck_counts(reader(sd, ["ENTER"]))
            good = counts[:1] == [want]
            ok &= good
            print(("ok   " if good else "FAIL ") + f"new +{new_extra}, reviews +{review_extra} (studied today "
                  f"{done}): deck list {counts[:1]}, Anki {want}")
    # Answer one review and undo it: the count goes back to the negative value.
    with tempfile.TemporaryDirectory() as tmp:
        import shutil

        sd, _, done = build(tmp, 0, 10)
        trial = os.path.join(tmp, "trial")
        shutil.copytree(sd, trial)
        reader(trial, ["ENTER", "ENTER", f"{GOOD} {GOOD}", "PAUSE"])
        after = studied_reviews(trial)
        reader(sd, ["ENTER", "ENTER", f"{GOOD} {GOOD}", UNDO, "PAUSE"])  # Undo lives in the session
        undone = studied_reviews(sd)
        good = after is not None and after == done["rev"] + 1 and undone == done["rev"]
        ok &= good
        print(("ok   " if good else "FAIL ") + f"reviews studied today {done['rev']}: {after} after an answer, "
              f"{undone} after its Undo")
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
