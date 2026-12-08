"""Notes deleted on the reader ("Delete note"; D lines, undone by U lines) are
deleted in Anki by the merge, after the reader's reviews of them are added.

    python tools/test_delete.py      (Anki oracle venv, like test_merge.py)
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge_edges import Reader  # noqa: E402
from x4proanki.exporter import PendingReviewsError, export_decks  # noqa: E402
from x4proanki.merger import merge_log, read_log  # noqa: E402

ok = True


def check(cond, msg):
    global ok
    if not cond:
        ok = False
        print("FAIL:", msg)


class DeletingReader(Reader):
    def delete(self, nid: int, at_ms: int) -> int:
        self.seq += 1
        self.lines.append(f"D,{self.export_id},{self.seq},{nid},{at_ms}\n")
        return self.seq

    def undo(self, seq: int) -> None:
        self.lines.append(f"U,{self.export_id},{seq}\n")


def fresh(n_notes: int = 5):
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    m = col.models.by_name("Basic")
    did = col.decks.id("T")
    for i in range(n_notes):
        note = col.new_note(m)
        note["Front"], note["Back"] = f"q{i}", f"a{i}"
        col.add_note(note, did)
    cids = sorted(col.find_cards('"deck:T"'))
    sd, state = os.path.join(tmp, "sd"), os.path.join(tmp, "state")
    rep = export_decks(col, [did], sd, state)
    reader = DeletingReader(sd, rep.export_id)
    return col, did, cids, sd, state, reader


def nid_of(col, cid: int) -> int:
    return col.get_card(cid).nid


def main() -> int:
    now = int(time.time() * 1000)

    # 1. Answer, then delete the note: the review is in Anki's history, the note is gone,
    #    and the deletion is an ordinary change (no full sync with AnkiWeb).
    col, did, cids, sd, state, reader = fresh()
    scm = col.db.scalar("select scm from col")
    nid0 = nid_of(col, cids[0])
    reader.answer(cids[0], 3, now)
    reader.delete(nid0, now + 1000)
    reader.answer(cids[1], 3, now + 2000)
    reader.write()
    log = read_log(open(os.path.join(sd, "anki", "reviews.log")).read())
    check(len(log.answers) + len(log.deletes) == 3, f"answers and the deletion are pending ({log})")
    try:
        export_decks(col, [did], sd, state)
        check(False, "export over an unmerged deletion was not refused")
    except PendingReviewsError:
        pass
    res = merge_log(col, sd, state)
    check(res.notes_deleted == 1, f"one note deleted ({res})")
    check(not col.db.scalar("select 1 from notes where id = ?", nid0), "note gone in Anki")
    check(not col.db.scalar("select 1 from cards where id = ?", cids[0]), "its card gone in Anki")
    check(col.db.scalar("select count() from revlog where cid = ?", cids[0]) == 1, "its review kept in the history")
    check(col.db.scalar("select count() from revlog where cid = ?", cids[1]) == 1, "other review merged")
    check(col.db.scalar("select 1 from graves where oid = ? and type = 1", nid0) == 1, "grave for AnkiWeb sync")
    check(col.db.scalar("select scm from col") == scm, "schema unchanged: AnkiWeb syncs incrementally")
    res2 = merge_log(col, sd, state)
    check(res2.notes_deleted == 0 and res2.reviews == 0, f"nothing merged twice ({res2})")
    export_decks(col, [did], sd, state)  # the next export works and leaves the note out
    col.close()

    # 2. Deleted then undone on the reader: the note stays.
    col, did, cids, sd, state, reader = fresh()
    nid1 = nid_of(col, cids[1])
    seq = reader.delete(nid1, now)
    reader.undo(seq)
    reader.answer(cids[1], 1, now + 1000)
    reader.write()
    res = merge_log(col, sd, state)
    check(res.notes_deleted == 0, f"undone deletion not applied ({res})")
    check(col.db.scalar("select 1 from notes where id = ?", nid1) == 1, "note kept")
    check(res.reviews == 1, "the later answer merged")
    col.close()

    # 3. Already deleted in Anki, and edited in Anki after the export: no error; an
    #    edited note is still deleted (a deletion wins, as a grave in Anki's sync).
    col, did, cids, sd, state, reader = fresh()
    gone, edited = nid_of(col, cids[2]), nid_of(col, cids[3])
    col.remove_notes([gone])
    note = col.get_note(edited)
    note["Back"] = "changed in Anki"
    col.update_note(note)
    reader.delete(gone, now)
    reader.delete(edited, now + 1000)
    reader.write()
    res = merge_log(col, sd, state)
    check(res.notes_deleted == 1, f"edited note deleted ({res})")
    check(not col.db.scalar("select 1 from notes where id = ?", edited), "edited note gone")
    check(not any("already gone" in n for n in res.notes), f"a note already gone in Anki is just skipped ({res.notes})")
    col.close()

    # 4. As in Anki's sync, a deletion on the reader wins also for a note that is no longer
    # in the export (moved out of the exported decks in Anki, or deleted on the reader
    # before a rollback brought its log back).
    col, did, cids, sd, state, reader = fresh()
    m = col.models.by_name("Basic")
    other = col.new_note(m)
    other["Front"] = "not exported"
    col.add_note(other, col.decks.id("Other"))
    reader.delete(other.id, now)
    reader.write()
    res = merge_log(col, sd, state)
    check(res.notes_deleted == 1 and not col.db.scalar("select 1 from notes where id = ?", other.id),
          f"a note outside the export deleted on the reader is deleted ({res})")
    col.close()

    # 5. A record type from newer firmware stops the merge instead of being dropped.
    col, did, cids, sd, state, reader = fresh()
    reader.answer(cids[0], 3, now)
    reader.write(f"Z,{reader.export_id},2,123\n")
    try:
        merge_log(col, sd, state)
        check(False, "unknown record type was ignored")
    except Exception as e:  # noqa: BLE001
        check("Update the add-on" in str(e), f"asks to update: {e}")
    check(col.db.scalar("select count() from revlog") == 0, "nothing merged")
    col.close()

    # 6. Damaged lines of known types (cut short, or joined to the next by a power cut)
    #    are skipped as damaged, not mistaken for newer records.
    col, did, cids, sd, state, reader = fresh()
    reader.answer(cids[0], 3, now)
    reader.write(f"D,{reader.export_id},2,123\nF,{reader.export_id},3,12D,{reader.export_id},4,5,6\n")
    res = merge_log(col, sd, state)
    check(res.reviews == 1 and any("damaged" in n for n in res.notes), f"damaged lines skipped ({res})")
    col.close()

    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
