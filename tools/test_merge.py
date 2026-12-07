"""End-to-end test of export + merge with Anki's sync rule (docs/DESIGN.md section 4).

The reader is simulated with ankicore (the same code the firmware calls) and a
reviews.log written in the firmware's format. Run with the Anki oracle venv:
    python tools/test_merge.py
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

from x4proanki import akffi, fmt  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402


def log_line(export_id: str, seq: int, rating: int, at_ms: int, taken: int, c, rl) -> str:
    """AnkiStore::appendAnswer() format."""
    opt = lambda has, v: v if has else "-"  # noqa: E731
    return ",".join(str(x) for x in [
        "A", export_id, seq, c.id, rating, at_ms, taken, c.ctype, c.queue, c.due, c.interval, c.ease_factor,
        c.reps, c.lapses, c.remaining_steps, opt(c.has_original_position, c.original_position),
        opt(c.has_memory_state, f"{c.stability:.4f}"), opt(c.has_memory_state, f"{c.difficulty:.3f}"),
        opt(c.has_desired_retention, f"{c.desired_retention:.2f}"), opt(c.has_decay, f"{c.decay:.3f}"),
        opt(c.has_last_review_time, c.last_review_time), rl.interval, rl.last_interval, rl.ease_factor,
        rl.review_kind, rl.leeched]) + "\n"


def main() -> int:
    from anki.collection import Collection
    from anki.scheduler.v3 import CardAnswer  # noqa: F401

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    col.set_config("fsrs", True)
    m = col.models.by_name("Basic")
    did = col.decks.id("T")
    for i in range(4):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"q{i}", f"a{i}"
        col.add_note(n, did)
    cids = sorted(col.find_cards('"deck:T"'))
    sd, state = os.path.join(tmp, "sd"), os.path.join(tmp, "state")
    os.makedirs(sd)
    rep = export_decks(col, [did], sd, state)
    export = json.load(open(os.path.join(sd, "anki", "export.json")))

    # --- the reader studies all four cards (Good) ---
    lib = akffi.load_lib()
    cfg = fmt.akconfig(export["presets"][0])
    cutoff = fmt.akcutoff(export)
    raw = open(os.path.join(sd, "anki", "cards.bin"), "rb").read()
    n = fmt.RECORD_SIZE
    recs = {fmt.akcard_from_bytes(raw[i * n:(i + 1) * n]).id: fmt.akcard_from_bytes(raw[i * n:(i + 1) * n])
            for i in range(len(raw) // n)}
    now_ms = int(time.time() * 1000)
    lines, device_final = [], {}
    for seq, cid in enumerate(cids, 1):
        t = akffi.AkTiming()
        at = now_ms + seq * 1000
        lib.h_timing(C.byref(cutoff), at // 1000, -time.localtime(at // 1000).tm_gmtoff // 60, C.byref(t))
        out, rl = akffi.AkCard(), akffi.AkRevlog()
        assert lib.h_answer(C.byref(recs[cid]), C.byref(cfg), C.byref(t), 3, at, 4000, C.byref(out), C.byref(rl)) == 0
        lines.append(log_line(rep.export_id, seq, 3, at, 4000, out, rl))
        device_final[cid] = out
    # an undone extra answer must be ignored; a flag on card 3 must arrive
    lines.append(lines[0].replace(f"{rep.export_id},1,", f"{rep.export_id},5,", 1))
    lines.append(f"U,{rep.export_id},5\n")
    lines.append(f"F,{rep.export_id},6,{cids[3]},1\n")
    open(os.path.join(sd, "anki", "reviews.log"), "w").write("".join(lines))

    # --- meanwhile in Anki: card 1 reviewed (Again) BEFORE the reader, card 2 suspended ---
    c1 = col.get_card(cids[1])
    c1.timer_started = time.time() - 3
    st = col._backend.get_scheduling_states(c1.id)
    col.sched.answer_card(col.sched.build_answer(card=c1, states=st, rating=0))
    col.db.execute("update revlog set id = ? where cid = ?", export["exported_at"] * 1000 + 500, c1.id)
    col.sched.suspend_cards([cids[2]])
    # Suspended after the reader's answer: Anki's state is the newer one.
    col.db.execute("update cards set mod = ? where id = ?", now_ms // 1000 + 100, cids[2])

    res = merge_log(col, sd, state, None)
    print(res)
    ok = True

    def check(cond, msg):
        nonlocal ok
        if not cond:
            ok = False
            print("FAIL:", msg)

    check(res.applied == 3 and res.revlog_only == 1 and res.flags == 1, "rule counts")
    check(col.get_card(cids[3]).user_flag() == 1, "flag merged")
    for cid in (cids[0], cids[1], cids[3]):  # unchanged in Anki, or the reader's answer is newer
        got = fmt.akcard_from_card(col.get_card(cid))
        exp = device_final[cid]
        check((got.ctype, got.queue, got.due, got.reps) == (exp.ctype, exp.queue, exp.due, exp.reps), f"rule 2 card {cid}")
    check(col.db.scalar("select count() from revlog where cid=?", cids[0]) == 1, "reader review added")
    # Card 1: reviewed in Anki before the reader -> the reader's (newer) state; both reviews in the history.
    check(col.db.scalar("select count() from revlog where cid=?", cids[1]) == 2, "both histories joined")
    c2 = col.get_card(cids[2])  # changed in Anki after the reader: stays suspended, history joined
    check(c2.queue == -1 and col.db.scalar("select count() from revlog where cid=?", c2.id) == 1, "Anki newer wins")
    # idempotent: merging the same (renamed) log again changes nothing
    os.replace(os.path.join(sd, "anki", f"reviews.merged-{rep.export_id}-6.log"),
               os.path.join(sd, "anki", "reviews.log"))
    res2 = merge_log(col, sd, state, None)
    check(res2.reviews == 0 and res2.skipped_already_merged == 4 and res2.flags == 0, f"idempotent {res2}")

    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
