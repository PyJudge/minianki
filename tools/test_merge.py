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


def reader_cards(sd: str, decks_of: dict | None = None, places: dict | None = None) -> dict:
    """The cards on the reader, by card id (every deck folder's cards.bin). `decks_of`
    is filled with card id -> deck id, `places` with card id -> (file, offset, note id)."""
    out = {}
    decks = os.path.join(sd, "anki", "decks")
    for did in sorted(os.listdir(decks)) if os.path.isdir(decks) else []:
        path = os.path.join(decks, did, "cards.bin")
        raw = open(path, "rb").read()
        for i in range(len(raw) // fmt.RECORD_SIZE):
            r = raw[i * fmt.RECORD_SIZE:(i + 1) * fmt.RECORD_SIZE]
            a = fmt.akcard_from_bytes(r)
            out[a.id] = a
            if decks_of is not None:
                decks_of[a.id] = int(did)
            if places is not None:
                places[a.id] = (path, i * fmt.RECORD_SIZE, fmt.RECORD_TAIL.unpack(r[-fmt.RECORD_TAIL.size:])[0])
    return out


FIRMWARE = "2.1.0-minianki" + (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip() + "-test"


class Reader:
    """Answers cards like the firmware: writes reviews.log, cards.bin (the answered cards'
    records, flags, deleted notes) and state.json with today's counts (the deck and its
    parents, as AnkiStore.cpp noteAnswer) and buried notes."""

    def __init__(self, sd: str, export_id: str | None = None):
        self.sd = sd
        self.export = json.load(open(os.path.join(sd, "anki", "export.json")))
        self.export_id = export_id or self.export["export_id"]
        self.lib = akffi.load_lib()
        self.cutoff = fmt.akcutoff(self.export)
        self.deck_of: dict = {}
        self.places: dict = {}
        self.cards = reader_cards(sd, self.deck_of, self.places)
        self.answered: set[int] = set()
        self.save_cards = True  # False: the power went after the log was written, before cards.bin
        self.lines: list[str] = []
        self.counted: list[tuple[int, int, int]] = []  # (deck index, queue answered from, day)
        self.seq = 0
        self.last_ms = 0

    def _deck_index(self, cid: int) -> int:
        return [d["id"] for d in self.export["decks"]].index(self.deck_of[cid])

    def answer(self, cid: int, rating: int, at_ms: int, taken: int = 3000, leech: bool = False) -> None:
        t = akffi.AkTiming()
        self.lib.h_timing(C.byref(self.cutoff), at_ms // 1000, -time.localtime(at_ms // 1000).tm_gmtoff // 60,
                          C.byref(t))
        di = self._deck_index(cid)
        cfg = fmt.akconfig(self.export["presets"][self.export["decks"][di]["preset"]])
        out, rl = akffi.AkCard(), akffi.AkRevlog()
        assert self.lib.h_answer(C.byref(self.cards[cid]), C.byref(cfg), C.byref(t), rating, at_ms, taken,
                                 C.byref(out), C.byref(rl)) == 0
        self.seq += 1
        line = log_line(self.export_id, self.seq, rating, at_ms, taken, out, rl)
        self.lines.append(line[:line.rindex(",")] + ",1\n" if leech else line)
        self.counted.append((di, fmt.restored_queue(self.cards[cid]), t.days_elapsed))
        self.cards[cid] = out
        self.answered.add(cid)
        self.last_ms = at_ms

    def undo_last(self) -> None:
        """Takes back the last answer (a U line; its count goes too)."""
        self.lines.append(f"U,{self.export_id},{self.seq}\n")
        self.counted.pop()

    def write(self, extra: str = "", bury: list[tuple[int, int]] = (), append: bool = False) -> None:
        """`bury`: (note id, kinds: 1 new, 2 review, 4 interday) the answers buried."""
        with open(os.path.join(self.sd, "anki", "reviews.log"), "a" if append else "w") as f:
            f.write("".join(self.lines) + extra)
        if self.save_cards:
            self._write_cards("".join(self.lines) + extra)
        if append:
            self.lines = []
        path = os.path.join(self.sd, "anki", "state.json")
        state = json.load(open(path)) if os.path.exists(path) else {}
        decks = self.export["decks"]
        if state.get("export_id") != self.export_id:
            state = {"export_id": self.export_id, "day": self.export["today"],
                     "decks": [{"new": 0, "rev": 0, "mistakes": []} for _ in decks]}
        names = [d["name"] for d in decks]
        for di, queue, day in self.counted:
            if day > state["day"]:  # a new day starts empty (AnkiStore.cpp rollDay)
                state.update(day=day, decks=[{"new": 0, "rev": 0, "mistakes": []} for _ in decks])
                state.pop("buried", None)
            key = "new" if queue == 0 else "rev" if queue in (2, 3) else None
            parts = names[di].split("::")
            for k in range(len(parts), 0, -1):
                if key and "::".join(parts[:k]) in names:
                    state["decks"][names.index("::".join(parts[:k]))][key] += 1
        self.counted = []
        if bury:
            state["buried"] = sorted(set(state.get("buried", [])) | {nid * 8 + kinds for nid, kinds in bury})
        state["seq"] = self.seq
        json.dump(state, open(path, "w"))
        with open(os.path.join(self.sd, "anki", fmt.FIRMWARE_FILE), "w") as f:
            f.write(FIRMWARE + "\n")


def _set_flags(path: str, offset: int, on: int = 0, off: int = 0) -> None:
    at = offset + fmt.RECORD_SIZE - fmt.RECORD_TAIL.size
    with open(path, "r+b") as f:
        f.seek(at)
        tail = list(fmt.RECORD_TAIL.unpack(f.read(fmt.RECORD_TAIL.size)))
        tail[2] = (tail[2] | on) & ~off
        f.seek(at)
        f.write(fmt.RECORD_TAIL.pack(*tail))


def _reader_write_cards(self, text: str) -> None:
    """cards.bin as the firmware leaves it after these log lines: each answered card's
    state in its record, flags set and cleared, the cards of deleted notes hidden (and
    shown again when the deletion is undone)."""
    for cid in self.answered:
        path, offset, _nid = self.places[cid]
        with open(path, "r+b") as f:
            f.seek(offset)
            f.write(bytes(self.cards[cid]))
    self.answered = set()
    deleted: dict[str, int] = {}  # seq -> note
    for p in (ln.split(",") for ln in text.splitlines()):
        try:
            if p[0] == "F" and int(p[3]) in self.places:
                path, offset, _nid = self.places[int(p[3])]
                _set_flags(path, offset, **({"on": fmt.FLAG_MARKED} if p[4] == "1" else {"off": fmt.FLAG_MARKED}))
            elif p[0] == "D" or (p[0] == "U" and p[2] in deleted):
                nid = int(p[3]) if p[0] == "D" else deleted[p[2]]
                deleted[p[2]] = nid
                for path, offset, note in self.places.values():
                    if note == nid:
                        _set_flags(path, offset, **({"on": fmt.FLAG_DELETED} if p[0] == "D" else {"off": fmt.FLAG_DELETED}))
        except (ValueError, IndexError):
            pass  # a line a test damaged on purpose


Reader._write_cards = _reader_write_cards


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
    from testclock import Collection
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
    reader = Reader(sd)
    now_ms = int(time.time() * 1000)
    for seq, cid in enumerate(cids, 1):
        reader.answer(cid, 3, now_ms + seq * 1000, taken=4000)
    device_final = dict(reader.cards)
    # an undone extra answer must be ignored; a flag on card 3 must arrive
    extra = reader.lines[0].replace(f"{rep.export_id},1,", f"{rep.export_id},5,", 1)
    reader.write(extra + f"U,{rep.export_id},5\nF,{rep.export_id},6,{cids[3]},1\n")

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
    # The log stays on the reader until the sync ends, and a copy is kept on the computer.
    check(os.path.exists(os.path.join(sd, "anki", "reviews.log")), "the log stays until the sync ends")
    kept = os.listdir(os.path.join(state, "logs"))
    check(len(kept) == 1 and rep.export_id in kept[0], f"merged log kept on the computer: {kept}")
    check(col.get_config("x3anki_merged", None) is None, "nothing recorded in the collection")
    # idempotent: merging the same log again changes nothing (reviews are told by their id)
    before = {c: bytes(fmt.akcard_from_card(col.get_card(c))) for c in cids}
    res2 = merge_log(col, sd, state, None)
    check(res2.reviews == 0 and res2.skipped_already_merged == 4 and res2.flags == 0, f"idempotent {res2}")
    check(before == {c: bytes(fmt.akcard_from_card(col.get_card(c))) for c in cids}, "cards as they were")
    check(len(os.listdir(os.path.join(state, "logs"))) == 1, "the same log is kept once")
    check(col.db.scalar("select count() from revlog") == 5, "no review added twice")

    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
