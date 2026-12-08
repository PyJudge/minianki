"""The reader's card files against its log, and cards the reader could not answer:

1. reviews.log is written before cards.bin. After a power cut between the two the reader
   writes the last logged change to cards.bin when it next starts: an answer, a flag, a
   note deletion, the undo of a deletion; also a flag set in practice. (A deck that does not change in Anki is never
   sent again, so nothing else would bring the two back in step.)
2. The reader leaves its firmware version in /anki/firmware.txt whenever an export is on
   the card, also one it cannot read: the add-on, syncing the SD card folder, then knows
   the firmware was updated.
3. An FSRS card without a memory state (a new card given a due date) is answered, as in
   Anki, instead of stopping the deck.

    python tools/test_reader_cards.py      (Anki oracle venv; needs the X4 Pro simulator built)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The simulator reads the time in UTC; Anki here must count days in the same zone.
os.environ["TZ"] = "UTC"
time.tzset()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))
sys.path.insert(0, str(ROOT / "tools"))

from test_merge import Reader, reader_cards  # noqa: E402
from x4proanki import checks, fmt  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def run(sd: str, keys: str = "2500:ENTER;6000:QUIT") -> list[str]:
    """Starts the reader on the SD folder with the keys; returns its screens (text)."""
    fw = ROOT / "firmware"
    sim = os.environ.get("SIM_BIN") or str(fw / ".pio/build/simulator_x4_pro/program")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CROSSPOINT_SIM_")}
    env.update(SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=keys)
    r = subprocess.run([sim], cwd=fw, env=env, capture_output=True, text=True, timeout=120)
    return [ln.split("SCREEN:", 1)[1] for ln in (r.stdout + r.stderr).splitlines() if "SCREEN:" in ln]


def flags_of(sd: str, did: int) -> dict[int, int]:
    """Card id -> record flags (fmt.FLAG_MARKED, fmt.FLAG_DELETED) in the deck's cards.bin."""
    raw = open(os.path.join(sd, "anki", "decks", str(did), "cards.bin"), "rb").read()
    out = {}
    for i in range(0, len(raw), fmt.RECORD_SIZE):
        r = raw[i:i + fmt.RECORD_SIZE]
        out[fmt.akcard_from_bytes(r).id] = fmt.RECORD_TAIL.unpack(r[-fmt.RECORD_TAIL.size:])[2]
    return out


def went_down_in(sd: str, deck_index: int, export_id: str | None, practice: bool = False) -> None:
    """The reader's note of the deck it was studying (/.crosspoint/anki.json), as a power
    cut leaves it; None: as leaving the deck leaves it."""
    os.makedirs(os.path.join(sd, ".crosspoint"), exist_ok=True)
    json.dump({"resume_deck": deck_index if export_id else -1, "resume_practice": practice,
               "resume_export": export_id or "", "resume_card": -1},
              open(os.path.join(sd, ".crosspoint", "anki.json"), "w"))


def main() -> int:
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("Cards")
    for i in range(4):
        note = col.new_note(col.models.by_name("Basic (and reversed card)" if i == 0 else "Basic"))
        note["Front"], note["Back"] = f"q{i}", f"a{i}"
        col.add_note(note, did)
    cids = sorted(col.find_cards('"deck:Cards"'))
    note0 = col.get_card(cids[0]).nid
    both = [c for c in cids if col.get_card(c).nid == note0]  # the two cards of the first note
    single = [c for c in cids if c not in both]
    sd = os.path.join(tmp, "sd")
    rep = export_decks(col, [did], sd, os.path.join(tmp, "state"))
    log = os.path.join(sd, "anki", "reviews.log")
    eid = rep.export_id

    # 1a. An answer is in the log, the power went before cards.bin was written.
    reader = Reader(sd)
    reader.save_cards = False  # the power goes after the log line, before cards.bin
    reader.answer(single[0], 3, int(time.time() * 1000))
    reader.write()
    want = reader.cards[single[0]]
    check(reader_cards(sd)[single[0]].reps == 0 and want.reps == 1, "the log has an answer that cards.bin does not")
    went_down_in(sd, 0, None)
    run(sd)
    check(reader_cards(sd)[single[0]].reps == 0, "after leaving a deck in order nothing is looked for or written")
    went_down_in(sd, 0, eid)
    screens = run(sd)
    got = reader_cards(sd)[single[0]]
    check((got.reps, got.ctype, got.queue, got.due, got.interval, got.remaining_steps) ==
          (want.reps, want.ctype, want.queue, want.due, want.interval, want.remaining_steps),
          "went down inside the deck: the next start writes the logged answer to cards.bin",
          (got.reps, got.queue, got.due, screens[-1:]))
    check(all(c.reps == 0 for cid, c in reader_cards(sd).items() if cid != single[0]), "and no other card")

    # 1b. A flag set, a note deleted, and that deletion undone: each as the log's last line.
    with open(log, "a") as f:
        f.write(f"F,{eid},7,{single[1]},1,{int(time.time() * 1000)}\n")
    went_down_in(sd, 0, eid)
    run(sd)
    check(flags_of(sd, did)[single[1]] == fmt.FLAG_MARKED and reader_cards(sd)[single[0]].reps == 1,
          "a logged flag is written", flags_of(sd, did))
    with open(log, "a") as f:
        f.write(f"D,{eid},8,{note0},{int(time.time() * 1000)}\n")
    went_down_in(sd, 0, eid)
    screens = run(sd)
    flags = flags_of(sd, did)
    check(all(flags[c] == fmt.FLAG_DELETED for c in both) and flags[single[1]] == fmt.FLAG_MARKED and flags[single[2]] == 0,
          "a logged note deletion hides both cards of the note, and no other", flags)
    check("Cards | 2  1  0" in screens[-1], "the deck list counts without them (2 new, 1 learning)", screens[-1:])
    with open(log, "a") as f:
        f.write(f"U,{eid},8\n")
    went_down_in(sd, 0, eid)
    screens = run(sd)
    flags = flags_of(sd, did)
    check(all(flags[c] == 0 for c in both) and flags[single[1]] == fmt.FLAG_MARKED,
          "the logged undo of the deletion shows them again", flags)
    check("Cards | 4  1  0" in screens[-1], "and they are counted again", screens[-1:])
    # A line cut short by the power cut is no change: the line before it was written whole.
    with open(log, "a") as f:
        f.write(f"D,{eid},9,{note0}")
    went_down_in(sd, 0, eid)
    run(sd)
    check(all(flags_of(sd, did)[c] == 0 for c in both), "a last line cut short is not acted on", flags_of(sd, did))
    check(open(log).read().endswith(f"U,{eid},8\n"), "and is removed: the next line is not joined to it",
          open(log).read()[-60:])
    # 1c. In practice (a finished deck studied again) only flags are logged; one is repaired too.
    with open(log, "a") as f:
        f.write(f"F,{eid},10,{single[2]},1,{int(time.time() * 1000)}\n")
    went_down_in(sd, 0, eid, practice=True)
    run(sd)
    check(flags_of(sd, did)[single[2]] == fmt.FLAG_MARKED, "went down in practice: the logged flag is written",
          flags_of(sd, did))

    # 2. The firmware note.
    note_path = os.path.join(sd, "anki", fmt.FIRMWARE_FILE)
    version = open(note_path).read() if os.path.exists(note_path) else None
    check(bool(version) and checks.card_firmware(sd) == version, "the reader left its firmware version on the card", version)
    old = os.path.join(tmp, "old-card")
    os.makedirs(os.path.join(old, "anki"))
    export = json.load(open(os.path.join(sd, "anki", "export.json")))
    json.dump({**export, "version": 4}, open(os.path.join(old, "anki", "export.json"), "w"))
    json.dump({"export_id": eid, "seq": 0, "day": export["today"], "decks": []},
              open(os.path.join(old, "anki", "state.json"), "w"))
    screens = run(old)
    check("too old: sync again" in screens[-1], "an export of an older layout: the reader asks for a sync", screens[-1:])
    check(checks.card_firmware(old) == version, "and still leaves its version in firmware.txt for the add-on",
          checks.card_firmware(old))
    empty = os.path.join(tmp, "empty-card")
    os.makedirs(os.path.join(empty, "anki"))
    open(os.path.join(empty, "anki", "notes.txt"), "w").write("mine")
    run(empty)
    check(os.listdir(os.path.join(empty, "anki")) == ["notes.txt"], "nothing is written into an /anki without an export",
          os.listdir(os.path.join(empty, "anki")))

    # 3. FSRS: a new card given a due date has no memory state. The reader answers it.
    col.set_config("fsrs", True)
    fsrs = col.decks.id("Fsrs")
    note = col.new_note(col.models.by_name("Basic"))
    note["Front"], note["Back"] = "due today", "answer"
    col.add_note(note, fsrs)
    card = note.cards()[0].id
    col.sched.set_due_date([card], "0")
    sd3 = os.path.join(tmp, "sd-fsrs")
    export_decks(col, [fsrs], sd3, os.path.join(tmp, "state-fsrs"))
    check(not reader_cards(sd3)[card].has_memory_state, "a review card without interval or memory state is on the reader")
    # Deck list > the deck > show the answer > Good (the touch bar's Good).
    good = "TAP:410,760"
    screens = run(sd3, f"2500:ENTER;4500:ENTER;6500:{good};8500:{good};11500:QUIT")
    text = " ".join(screens)
    check("due | today" in text and "answer" in text and "no FSRS memory state" not in text
          and "Scheduler error" not in text, "the card is shown and answered without an error", screens[-3:])
    after = reader_cards(sd3)[card]
    answers = [ln for ln in open(os.path.join(sd3, "anki", "reviews.log")) if ln.startswith("A,")] \
        if os.path.exists(os.path.join(sd3, "anki", "reviews.log")) else []
    check(len(answers) == 1 and after.reps == 1 and after.has_memory_state and after.interval >= 1,
          "its answer is logged and the card scheduled", (answers, after.reps, after.interval))
    col.close()

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
