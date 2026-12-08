"""Delete deck on the reader (deck list > Menu > Delete deck): a confirmation counts the
deck's answers not yet in Anki, then an X line goes to reviews.log and the deck and
its subdecks disappear from the list, from studying a parent and from Today's
mistakes, also after a restart (the log stays on the reader until a sync ends).
Also: an empty export (no decks) and the export versions the reader accepts.

    python tools/test_deck_delete.py      (Anki oracle venv; simulator_x4_pro built)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_practice import AGAIN, DECK_MENU, MENU, run  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402

LEAVE = [MENU, "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"]  # the review menu's last item
DELETE_DECK = [DECK_MENU, "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"]  # the deck list menu's 5th item
ok = True


def check(cond: bool, msg: str, seen) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def build(tmp: str) -> tuple[str, list[str]]:
    """P (2 cards) with P::C1 (3) and P::C2 (2), Z (2), E with only E::S (2)."""
    from anki.collection import Collection

    col = Collection(os.path.join(tmp, "c.anki2"))
    m = col.models.by_name("Basic")
    for deck, n in (("P", 2), ("P::C1", 3), ("P::C2", 2), ("Z", 2), ("E::S", 2)):
        did = col.decks.id(deck)
        for i in range(n):
            note = col.new_note(m)
            note["Front"], note["Back"] = f"{deck}-q{i}", f"a{i}"
            col.add_note(note, did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [col.decks.id(d) for d in ("P", "Z", "E")], sd, os.path.join(tmp, "state"))
    col.close()
    names = [d["name"] for d in export_json(sd)["decks"]]
    return sd, names


def export_json(sd: str) -> dict:
    return json.load(open(os.path.join(sd, "anki", "export.json")))


def log_lines(sd: str) -> list[str]:
    path = os.path.join(sd, "anki", "reviews.log")
    return open(path).read().splitlines() if os.path.exists(path) else []


def says(screen: str, text: str) -> bool:
    """The words of `text` appear in order on the screen (a dialog's wrapped lines
    come between the list rows it covers)."""
    words = iter(screen.replace("|", " ").split())
    return all(w in words for w in text.split())


def rows(screen: str) -> list[str]:
    return [p.strip() for p in screen.split("|")]


def delete_steps(visible: list[str], name: str, confirm: bool) -> list[str]:
    """Menu > Delete deck > the deck (by its place among the shown decks) > Delete or Cancel."""
    return DELETE_DECK + ["DOWN"] * visible.index(name) + ["ENTER"] + (["DOWN", "ENTER"] if confirm else ["ENTER"])


def copy_sd(sd: str, tmp: str, name: str) -> str:
    out = os.path.join(tmp, name)
    shutil.copytree(sd, out)
    return out


def main() -> int:
    tmp = tempfile.mkdtemp()
    sd, names = build(tmp)
    eid = export_json(sd)["export_id"]
    check(export_json(sd)["version"] == 5, "the add-on writes a version 5 export", export_json(sd)["version"])
    fresh = copy_sd(sd, tmp, "fresh")
    order = names  # every deck shown at first, in export order (by name)
    check(sorted(names) == ["E", "E::S", "P", "P::C1", "P::C2", "Z"], "exported decks", names)

    # Answer a C1 card Again (one A line, a mistake), leave, then ask to delete Z and
    # cancel: Z has no answers, and Cancel (preselected) keeps it.
    shown = run(sd, ["ENTER"] + ["DOWN"] * order.index("P::C1") + ["ENTER", AGAIN, AGAIN] + LEAVE + delete_steps(order, "Z", False))
    check(len(shown) > 1 and says(shown[-2], "0 reviews not yet in Anki are deleted with this deck. "
                                  "Anki keeps the deck. Delete Z from the reader? Cancel Delete"),
          "the confirmation for Z counts 0 reviews", shown[-2:-1])
    check("New and missed" in shown[-1] and "| Z |" in shown[-1] and not any(ln[0] == "X" for ln in log_lines(sd)),
          "Cancel keeps Z and writes no X line", (shown[-1:], log_lines(sd)))

    # Delete P::C1: the confirmation counts its one answer.
    shown = run(sd, ["ENTER"] + delete_steps(order, "P::C1", True))
    check(len(shown) > 1 and says(shown[-2], "1 review not yet in Anki is deleted with this deck. "
                                  "Anki keeps the deck. Delete P / C1 from the reader?"),
          "the confirmation for P::C1 counts its 1 answer", shown[-2:-1])
    after = rows(shown[-1])
    check("C1" not in after and "P" in after and "C2" in after and "New and missed" not in shown[-1],
          "P::C1 is gone from the list and from New and missed; P and P::C2 stay", shown[-1:])
    x = [ln for ln in log_lines(sd) if ln.startswith("X,")]
    parts = x[0].split(",") if x else []
    check(len(x) == 1 and parts[1] == eid and parts[2] == "2" and parts[3] == str(names.index("P::C1"))
          and len(parts) == 5 and parts[4].isdigit(), "one X line: export id, next seq, deck index, time", x)

    # A new start on the same SD: still hidden; studying P leaves C1's cards out (4 new: P's 2, C2's 2).
    shown = run(sd, ["ENTER"])
    check("C1" not in rows(shown[-1]) and "C2" in rows(shown[-1]), "hidden after a restart", shown[-1:])
    shown = run(sd, ["ENTER"] + ["DOWN"] * order.index("P") + ["ENTER"])
    check(rows(shown[-1])[1:3] == ["P", "4 0 0"] and "C1-" not in shown[-1],
          "studying P counts and shows no P::C1 card", shown[-1:])

    # state.json lost: the X line in the log still hides the deck, and the next line
    # takes a seq after the log's (a U line names the seq it cancels).
    lost = copy_sd(sd, tmp, "lost")
    os.remove(os.path.join(lost, "anki", "state.json"))
    shown = run(lost, ["ENTER"])
    check("C1" not in rows(shown[-1]) and "C2" in rows(shown[-1]), "hidden by the log's X line without state.json",
          shown[-1:])
    run(lost, ["ENTER"] + ["DOWN"] * order.index("Z") + ["ENTER", AGAIN, AGAIN] + LEAVE)
    seqs = [ln.split(",")[2] for ln in log_lines(lost)]
    check(seqs == ["1", "2", "3"], "the seq goes on after the log's", seqs)
    # A log that miniAnki 1.0.x left on the card is not read (the add-on moves those away).
    old = copy_sd(fresh, tmp, "old-log")
    open(os.path.join(old, "anki", f"reviews.merged-{eid}-9.log"), "w").write(x[0] + "\n" if x else "")
    shown = run(old, ["ENTER"])
    check("C1" in rows(shown[-1]), "a merged log of 1.0.x on the card hides nothing", shown[-1:])

    # E has no cards of its own: deleting E::S hides E too.
    sub = copy_sd(fresh, tmp, "sub")
    shown = run(sub, ["ENTER"] + delete_steps(order, "E::S", True))
    after = rows(shown[-1])
    check("E" not in after and "S" not in after and "Z" in after, "deleting E's only subdeck hides E", shown[-1:])

    # Mistakes in P::C1 and Z: All decks heads New and missed and practises both.
    both = copy_sd(fresh, tmp, "both")
    for name in ("P::C1", "Z"):  # a run each: the list starts on its first row
        shown = run(both, ["ENTER"] + ["DOWN"] * order.index(name) + ["ENTER", AGAIN, AGAIN] + LEAVE)
    after = rows(shown[-1])
    check(after[after.index("New and missed") + 1:][:2] == ["All decks", "2"] and "Z" in after,
          "All decks (2) heads New and missed, above each deck", shown[-1:])
    shown = run(both, ["ENTER"] + ["DOWN"] * len(order) + ["ENTER"])
    check(rows(shown[-1])[1:3] == ["All decks", "2 left"], "All decks practises the mistakes of both decks", shown[-1:])

    # Deleting every deck: the list says how to add decks; the Menu still works.
    every = copy_sd(fresh, tmp, "every")
    steps = ["ENTER"] + delete_steps(order, "P", True)
    left = [n for n in order if not n.startswith("P")]
    steps += delete_steps(left, "Z", True) + delete_steps(["E", "E::S"], "E", True) + [DECK_MENU]
    shown = run(every, steps)
    check(says(shown[-2], "No decks: add them with Sync on the computer."), "no deck left: the No decks text", shown[-2:-1])
    check("Connect to computer" in shown[-1] and "Delete deck" not in shown[-1],
          "the Menu opens without Delete deck", shown[-1:])
    xs = [ln.split(",")[3] for ln in log_lines(every) if ln.startswith("X,")]
    check(xs == [str(names.index(n)) for n in ("P", "Z", "E")], "X lines for P, Z, E", xs)

    # An empty export (no decks, empty files) loads.
    empty = copy_sd(fresh, tmp, "empty")
    j = export_json(empty)
    j["decks"], j["roots"], j["excluded"] = [], [], []
    json.dump(j, open(os.path.join(empty, "anki", "export.json"), "w"))
    shutil.rmtree(os.path.join(empty, "anki", "decks"))
    shown = run(empty, ["ENTER", DECK_MENU])
    check(says(shown[-2], "No decks: add them with Sync on the computer."), "an empty export loads", shown[-2:-1])
    check("Card text size" in shown[-1], "its Menu works", shown[-1:])

    # Versions: the reader reads 5 only; an older one says to sync again (its log stays).
    for version, want in ((4, "too old: sync again"), (6, "too new")):
        v = copy_sd(fresh, tmp, f"v{version}")
        j = export_json(v)
        j["version"] = version
        json.dump(j, open(os.path.join(v, "anki", "export.json"), "w"))
        shown = run(v, ["ENTER"])
        check(want in shown[-1], f"a version {version} export: {want}", shown[-1:])

    shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
