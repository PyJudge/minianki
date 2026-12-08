"""Which decks are on the reader (addon/x4proanki/readerdecks.py):

- a root takes its subdecks, also ones made later in Anki;
- a subdeck deleted on the reader stays off; checking it again brings it back;
- deleting a root takes it off; a deck gone from Anki is simply not there;
- X lines of the reader's reviews.log (it stays there until a sync ends) take decks off;
- a 1.3.1 export: the decks chosen on this computer, else each deck with cards;
- another collection's export is reported, not used.

    python tools/test_readerdecks.py      (Anki oracle venv)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from x4proanki import fmt, readerdecks as rd  # noqa: E402

ok = True


def check(cond, msg):
    global ok
    print(("ok   " if cond else "FAIL ") + msg)
    ok &= bool(cond)


def write_export(sd: str, export: dict, logs: dict[str, str] = {}) -> None:
    d = os.path.join(sd, "anki")
    os.makedirs(d, exist_ok=True)
    for n in os.listdir(d):
        os.remove(os.path.join(d, n))
    with open(os.path.join(d, "export.json"), "w") as f:
        json.dump(export, f)
    for name, text in logs.items():
        with open(os.path.join(d, name), "w") as f:
            f.write(text)


def main() -> int:
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    ids = {n: col.decks.id(n) for n in ("T", "T::R", "T::L", "T::L::X", "U", "V")}
    names = lambda dids: sorted(col.decks.name(i) for i in dids)  # noqa: E731
    coll = fmt.collection_id(col, create=True)

    r = rd.ReaderDecks(roots=[ids["T"]])
    check(names(rd.included(col, r.roots, r.excluded)) == ["T", "T::L", "T::L::X", "T::R"], "a root takes its subdecks")
    later = col.decks.id("T::New")
    check("T::New" in names(rd.included(col, r.roots, r.excluded)), "a subdeck made later in Anki comes along")
    rd.remove(col, r, ids["T::L"])
    check(names(rd.included(col, r.roots, r.excluded)) == ["T", "T::New", "T::R"], "a deleted subdeck stays off")
    rd.add(col, r, ids["T::L::X"])
    check(names(rd.included(col, r.roots, r.excluded)) == ["T", "T::L::X", "T::New", "T::R"],
          "checking a deck under a deleted one brings just that deck")
    rd.add(col, r, ids["T::L"])
    check(names(rd.included(col, r.roots, r.excluded)) == ["T", "T::L", "T::L::X", "T::New", "T::R"]
          and r.excluded == [] and r.roots == [ids["T"]], f"checking the deleted subdeck brings it back ({r})")
    rd.add(col, r, ids["U"])
    rd.remove(col, r, ids["T"])
    check(names(rd.included(col, r.roots, r.excluded)) == ["U"] and r.roots == [ids["U"]], "deleting a root")
    col.decks.remove([ids["U"]])
    check(rd.included(col, r.roots, r.excluded) == [], "a deck gone from Anki is simply not there")
    col.decks.remove([later])

    # From the reader's files: export.json and the X lines of its reviews.log (those of
    # another export do not count).
    sd = os.path.join(tmp, "sd")
    decks = [{"id": ids[n], "name": n, "first": 0, "count": 1} for n in ("T", "T::L", "T::L::X", "T::R", "V")]
    exp = {"version": 5, "collection": coll, "export_id": "e1", "roots": [ids["T"], ids["V"]], "excluded": [],
           "decks": decks}
    logs = {"reviews.log": "X,e1,7,1,1\nX,other,3,3,1\nX,e1,8,4,2\n",
            "reviews.merged-e1-3.log": "X,e1,3,3,1\n", "reviews.merged-other-4.log": "X,other,4,0,1\n"}
    write_export(sd, exp, logs)
    got = rd.read(col, sd)
    check(names(rd.included(col, got.roots, got.excluded)) == ["T", "T::R"],
          f"X lines of this export in reviews.log take T::L and V off ({got})")
    # An export of miniAnki 1.0.x (file layout 4): that reader also hid the decks of the X
    # lines in the merged logs it kept, so they count too (T::R was deleted before a sync).
    write_export(sd, dict(exp, version=4), logs)
    got = rd.read(col, sd)
    check(names(rd.included(col, got.roots, got.excluded)) == ["T"],
          f"1.0.x export: the X lines of its merged logs count too ({got})")

    # A card-less root whose subdecks were all deleted on the reader goes too (the reader hides it).
    decks2 = [{"id": ids["T"], "name": "T", "first": 0, "count": 0},
              {"id": ids["T::L"], "name": "T::L", "first": 0, "count": 1},
              {"id": ids["T::R"], "name": "T::R", "first": 1, "count": 1}]
    write_export(sd, dict(exp, roots=[ids["T"]], decks=decks2), {"reviews.log": "X,e1,8,1,1\nX,e1,9,2,2\n"})
    got = rd.read(col, sd)
    check(got.roots == [] and rd.included(col, got.roots, got.excluded) == [],
          f"card-less T with every subdeck deleted is off the reader ({got})")

    # 1.3.1 export: no roots, no ids.
    old = {"version": 3, "collection": coll, "export_id": "e2",
           "decks": [{"name": "T", "count": 0}, {"name": "T::R", "count": 2}, {"name": "V", "count": 3}]}
    write_export(sd, old)
    got = rd.read(col, sd, chosen_before=[ids["T"]])
    check(got.roots == [ids["T"]], "1.3.1: the decks chosen on this computer")
    got = rd.read(col, sd)
    check(sorted(got.roots) == sorted([ids["T::R"], ids["V"]]), f"1.3.1 elsewhere: each deck with cards ({got.roots})")

    write_export(sd, dict(exp, collection="someone-else"))
    got = rd.read(col, sd)
    check(got.other_collection and got.roots == [], "another collection's export is reported")
    check(rd.read(col, os.path.join(tmp, "empty")).roots == [], "no export: nothing on the reader")
    for broken, why in (("{not json", "unreadable export.json"), (None, "cards.bin without export.json")):
        d = os.path.join(tmp, "broken", "anki")
        os.makedirs(d, exist_ok=True)
        for n in os.listdir(d):
            os.remove(os.path.join(d, n))
        open(os.path.join(d, "cards.bin"), "wb").close()
        if broken:
            open(os.path.join(d, "export.json"), "w").write(broken)
        try:
            rd.read(col, os.path.join(tmp, "broken"))
            check(False, f"{why}: not refused")
        except rd.ReaderDecksError:
            check(True, f"{why}: refused, nothing guessed")
    # A card-less deck whose subdecks were all deleted on the reader is not sent back.
    from x4proanki.exporter import export_decks
    m = col.models.by_name("Basic")
    for n in ("P::Q::R", "P::S"):
        note = col.new_note(m)
        note["Front"], note["Back"] = n, "x"
        col.add_note(note, col.decks.id(n))
    r = rd.ReaderDecks(roots=[col.decks.id_for_name("P")])
    rd.remove(col, r, col.decks.id_for_name("P::Q::R"))
    sd2 = os.path.join(tmp, "sd2")
    export_decks(col, r.roots, sd2, os.path.join(tmp, "st"), excluded=r.excluded)
    sent = [d["name"] for d in json.load(open(os.path.join(sd2, "anki", "export.json")))["decks"]]
    check(sent == ["P", "P::S"], f"empty P::Q left out, P (cards below) kept ({sent})")
    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
