"""The rules of a 1.1.0 sync (docs/DESIGN.md section 6), one by one:

1. the reader's files: export.json holds nothing of today, state.json all of it;
2. only the decks that changed are made again; the others' folders, practice progress
   and buried notes stay;
3. checks before anything changes: firmware version, the reader's clock over Wi-Fi
   (as Anki: 5 minutes), unreadable files; another time zone is no question;
4. reviews the collection lost (rolled back) are found in the kept logs and added
   again, or declined once;
5. logs and backups are kept to a number;
6. a reader and computer left by miniAnki 1.0.x (file layout 4, merged logs on the
   reader, the merge record in the collection) are taken over;
7. an export interrupted while it is swapped in is finished or dropped.

    QT_QPA_PLATFORM=offscreen python tools/test_sync_rules.py      (Anki oracle venv)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge import FIRMWARE, Reader, log_line  # noqa: E402
from test_resend import Setup  # noqa: E402
import testclock  # noqa: E402
from x4proanki import akffi, backup, checks, exporter, fmt, readerdecks, readerstate  # noqa: E402
from x4proanki.exporter import compare, export_decks, restore_interrupted  # noqa: E402
from x4proanki.merger import merge_log, missing_reviews  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def read(sd: str, name: str) -> dict:
    return json.load(open(os.path.join(sd, "anki", name)))


def two_decks() -> tuple[Setup, int, int, list[int], list[int]]:
    """Decks P::A and P::B (two-card notes, bury new on) under P, exported with root P."""
    s = Setup(n=0)
    a, b = s.col.decks.id("P::A"), s.col.decks.id("P::B")
    conf = s.col.decks.config_dict_for_deck_id(a)
    conf["new"]["bury"] = True
    s.col.decks.update_config(conf)
    for d in (a, b):
        for i in range(3):
            note = s.col.new_note(s.col.models.by_name("Basic (and reversed card)"))
            note["Front"], note["Back"] = f"f{d % 9}{i}", f"b{d % 9}{i}"
            s.col.add_note(note, d)
    time.sleep(1.1)
    s.did = s.col.decks.id("P")
    s.export()
    return s, a, b, sorted(s.col.find_cards('"deck:P::A"')), sorted(s.col.find_cards('"deck:P::B"'))


def made_by_1_0_0(work: str) -> dict | None:
    """An SD folder and the computer's files as miniAnki 1.0.0 left them: decks T (4 notes,
    the last one's card flagged) and T::S (2 notes), exported by the 1.0.0 add-on's own
    code (git archive of its commit). None when that commit is not in this repository."""
    root = Path(__file__).resolve().parents[1]
    old = os.path.join(work, "addon-1.0.0")
    os.makedirs(old)
    archive = subprocess.run(["git", "archive", "8a8eb73", "addon"], cwd=root, capture_output=True)
    if archive.returncode or subprocess.run(["tar", "-x", "-C", old], input=archive.stdout).returncode:
        return None
    script = '''
import json, os, sys, time
sys.path.insert(0, os.path.join(sys.argv[1], "addon"))
from anki.collection import Collection
from x4proanki.exporter import export_decks
work = sys.argv[2]
col = Collection(os.path.join(work, "c.anki2"))
col.set_config("rollover", int(sys.argv[3]))
did, sub = col.decks.id("T"), col.decks.id("T::S")
for i in range(6):
    n = col.new_note(col.models.by_name("Basic"))
    n["Front"], n["Back"] = f"q{i}", f"a{i}"
    col.add_note(n, did if i < 4 else sub)
cids, sub_cids = sorted(col.find_cards('"deck:T" -"deck:T::S"')), sorted(col.find_cards('"deck:T::S"'))
col.set_user_flag_for_cards(4, [cids[3]])
time.sleep(1.1)
sd, state = os.path.join(work, "sd"), os.path.join(work, "state")
os.makedirs(sd)
rep = export_decks(col, [did], sd, state)
col.close()
json.dump({"collection": os.path.join(work, "c.anki2"), "sd": sd, "state": state, "export_id": rep.export_id,
           "did": did, "sub_did": sub, "cids": cids, "sub_cids": sub_cids}, open(os.path.join(work, "made.json"), "w"))
'''
    r = subprocess.run([sys.executable, "-c", script, old, work, str(testclock.rollover())], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("the 1.0.0 add-on could not export:\n" + r.stderr[-2000:])
    return json.load(open(os.path.join(work, "made.json")))


class Reader1_0:
    """A 1.0.x reader: one /anki/cards.bin for all decks, rewritten in place as it answers,
    flags and deletes; the log lines are those of 1.1.0."""

    def __init__(self, sd: str):
        self.anki = os.path.join(sd, "anki")
        self.export = read(sd, "export.json")
        self.raw = bytearray(open(os.path.join(self.anki, "cards.bin"), "rb").read())
        self.at = {fmt.akcard_from_bytes(self.raw[i:i + fmt.RECORD_SIZE]).id: i
                   for i in range(0, len(self.raw), fmt.RECORD_SIZE)}
        self.lib, self.lines, self.seq, self.now = akffi.load_lib(), "", 0, int(time.time() * 1000)
        self.day = 0

    def _line(self, kind: str, rest: str) -> None:
        self.seq += 1
        self.now += 1000
        self.lines += f"{kind},{self.export['export_id']},{self.seq},{rest}\n"

    def _tail(self, cid: int, flags_set: int = 0, flags_clear: int = 0) -> None:
        i = self.at[cid] + fmt.RECORD_SIZE - fmt.RECORD_TAIL.size
        tail = list(fmt.RECORD_TAIL.unpack(self.raw[i:i + fmt.RECORD_TAIL.size]))
        tail[2] = (tail[2] | flags_set) & ~flags_clear
        self.raw[i:i + fmt.RECORD_TAIL.size] = fmt.RECORD_TAIL.pack(*tail)

    def answer(self, cid: int) -> None:
        import ctypes as C
        deck = next(d for d in self.export["decks"] if d["first"] <= self.at[cid] // fmt.RECORD_SIZE < d["first"] + d["count"])
        cfg, cutoff, t = fmt.akconfig(self.export["presets"][deck["preset"]]), fmt.akcutoff(self.export), akffi.AkTiming()
        self.now += 1000
        self.lib.h_timing(C.byref(cutoff), self.now // 1000, -time.localtime(self.now // 1000).tm_gmtoff // 60, C.byref(t))
        card = fmt.akcard_from_bytes(bytes(self.raw[self.at[cid]:self.at[cid] + fmt.RECORD_SIZE]))
        out, rl = akffi.AkCard(), akffi.AkRevlog()
        assert self.lib.h_answer(C.byref(card), C.byref(cfg), C.byref(t), 3, self.now, 3000, C.byref(out), C.byref(rl)) == 0
        self.seq += 1
        self.lines += log_line(self.export["export_id"], self.seq, 3, self.now, 3000, out, rl)
        self.raw[self.at[cid]:self.at[cid] + len(bytes(out))] = bytes(out)
        self.day = t.days_elapsed

    def flag(self, cid: int, on: bool) -> None:
        self._line("F", f"{cid},{int(on)},{self.now}")
        self._tail(cid, fmt.FLAG_MARKED if on else 0, 0 if on else fmt.FLAG_MARKED)

    def delete_note(self, nid: int) -> None:
        self._line("D", f"{nid},{self.now}")
        for cid, i in self.at.items():
            if fmt.RECORD_TAIL.unpack(self.raw[i + fmt.RECORD_SIZE - fmt.RECORD_TAIL.size:i + fmt.RECORD_SIZE])[0] == nid:
                self._tail(cid, fmt.FLAG_DELETED)

    def delete_deck(self, name: str) -> None:
        self._line("X", f"{[d['name'] for d in self.export['decks']].index(name)},{self.now}")

    def write(self) -> None:
        open(os.path.join(self.anki, "cards.bin"), "wb").write(self.raw)
        open(os.path.join(self.anki, "reviews.log"), "w").write(self.lines)
        json.dump({"export_id": self.export["export_id"], "seq": self.seq, "day": self.day or self.export["today"],
                   "decks": [{"new": 0, "rev": 0, "mistakes": []} for _ in self.export["decks"]]},
                  open(os.path.join(self.anki, "state.json"), "w"))


def main() -> int:
    # 1. export.json: what does not change. state.json: today, written by the add-on.
    s, a, b, acids, bcids = two_decks()
    ex, st = read(s.sd, "export.json"), read(s.sd, "state.json")
    check(ex["version"] == 5 and [d["name"] for d in ex["decks"]] == ["P", "P::A", "P::B"]
          and [d["count"] for d in ex["decks"]] == [0, 6, 6], "export.json lists the decks", ex["decks"])
    check(not any(k in d for d in ex["decks"] for k in ("new_done", "rev_done", "mistakes", "first")),
          "export.json holds nothing of today")
    check(st["export_id"] == ex["export_id"] and st["day"] == s.col.sched.today and len(st["decks"]) == 3
          and all(d == {"new": 0, "rev": 0, "mistakes": []} for d in st["decks"]), "state.json starts the day", st)
    decks = os.path.join(s.sd, "anki", "decks")
    check(sorted(os.listdir(decks)) == sorted([str(a), str(b)]) and not os.path.exists(os.path.join(
        s.sd, "anki", "cards.bin")), "a folder per deck with cards, none for the parent", os.listdir(decks))

    # 2. The reader studies A (a sibling is buried there, a card is practised) and B is
    # edited in Anki: only B is made again. A's folder is untouched; A's buried note
    # and practice progress stay in the new state.json; today's counts are Anki's.
    reader = Reader(s.sd)
    now = int(time.time() * 1000)
    reader.answer(acids[0], 1, now + 1000)  # Again: a mistake, practised below
    reader.write(bury=[(s.nid(acids[0]), 1)])
    state_path = os.path.join(s.sd, "anki", "state.json")
    st = json.load(open(state_path))
    a_order = [c for c in readerstate.load(s.state, ex["export_id"])["decks"][str(a)]["cards"]]
    st["decks"][1].update(mistakes=[a_order.index(acids[0])], practiced=[a_order.index(acids[0])])
    json.dump(st, open(state_path, "w"))
    a_cards = os.path.join(decks, str(a), "cards.bin")
    open(a_cards, "r+b").write(b"\x07")  # the reader's own write
    a_inode = os.stat(a_cards).st_ino
    note = s.col.get_card(bcids[0]).note()
    note["Back"] = "edited"
    s.col.update_note(note)
    rep = s.merge()
    check(rep.reviews == 1 and s.col.get_card(acids[1]).queue == -2, "merged: the sibling is buried in Anki", rep)
    ch = compare(s.col, s.sd, s.state, [s.did], [])
    check(ch.decks == {b} and not ch.full and ch.reasons ==
          ["notes or note types (templates, styling) edited in Anki, for 2 cards"], "only B differs", (ch.decks, ch.reasons))
    exp = export_decks(s.col, [s.did], s.sd, s.state, changes=ch)
    check(exp.remade == [b] and exp.converted == 6 and exp.cards == 12, "only B is made again", exp)
    check(os.stat(a_cards).st_ino == a_inode and open(a_cards, "rb").read(1) == b"\x07",
          "A's folder is left as the reader has it")
    ex2, st2 = read(s.sd, "export.json"), read(s.sd, "state.json")
    check(ex2["export_id"] != ex["export_id"] and st2["export_id"] == ex2["export_id"], "a new export id")
    check(st2["decks"][1] == {"new": 1, "rev": 0, "mistakes": [a_order.index(acids[0])],
                              "practiced": [a_order.index(acids[0])]} and st2["decks"][0]["new"] == 1,
          "A's count, practice list and progress are in the new state.json", st2["decks"])
    check(st2.get("buried") == [s.nid(acids[0]) * 8 + 1], "A's buried note stays buried on the reader", st2.get("buried"))
    check(not os.path.exists(os.path.join(s.sd, "anki", "reviews.log")), "the merged log is gone from the card")
    check(s.why() == [], "and nothing is left to send", s.why())
    # A deck made again carries Anki's buried cards in its own records; the note leaves the list.
    note = s.col.get_card(acids[2]).note()
    note["Back"] = "edited too"
    s.col.update_note(note)
    ch = compare(s.col, s.sd, s.state, [s.did], [])
    export_decks(s.col, [s.did], s.sd, s.state, changes=ch)
    from test_merge import reader_cards
    check(ch.decks == {a} and reader_cards(s.sd)[acids[1]].queue == -2 and "buried" not in read(s.sd, "state.json")
          and s.why() == [], "A made again: its buried card is in its records", (ch.decks, s.why()))

    # 3. Checks before anything changes.
    mine = fmt.addon_version()
    major, minor = map(int, mine.split(".")[:2])
    for version, good in ((f"2.1.0-minianki{mine}-abc", True), (f"2.1.0-minianki{major}.{minor}.9-abc", True),
                          (f"2.1.0-minianki{major}.{minor - 1}.5-abc", False),
                          (f"2.1.0-minianki{major}.{minor + 1}.0-abc", False), ("2.1.0-rc", False), ("", False)):
        check((fmt.firmware_problem(version) is None) == good, f"firmware {version!r}: {'fits' if good else 'stops'}",
              fmt.firmware_problem(version))
    check("Update the add-on" in fmt.firmware_problem(f"x-minianki{major}.{minor + 1}.0-y"), "newer firmware: update the add-on")
    s = Setup()
    reader = Reader(s.sd)
    reader.answer(s.cids[0], 3, int(time.time() * 1000))
    reader.write()  # firmware.txt: this version, one new card today
    checks.before_sync(s.col, s.sd, s.state)
    check(True, "SD card folder with this firmware's firmware.txt: goes on")
    st = read(s.sd, "state.json")
    note_path = os.path.join(s.sd, "anki", fmt.FIRMWARE_FILE)
    open(note_path, "w").write("2.1.0-minianki1.0.1-abc\n")
    try:
        checks.before_sync(s.col, s.sd, s.state)
        check(False, "an older firmware in firmware.txt did not stop")
    except checks.StopSync as e:
        check("firmware 1.0.1" in str(e), "firmware.txt with an older firmware stops the sync", e)
    os.remove(note_path)
    checks.before_sync(s.col, s.sd, s.state)
    check(checks.card_firmware(s.sd) is None, "SD card folder without firmware.txt: only the files are checked")
    open(note_path, "w").write(FIRMWARE + "\n")
    other = Setup()
    open(os.path.join(other.sd, "anki", fmt.FIRMWARE_FILE), "w").write(FIRMWARE)
    other.export()
    check(sorted(os.listdir(os.path.join(other.sd, "anki"))) == ["decks", "export.json", fmt.FIRMWARE_FILE, "state.json"]
          and checks.card_firmware(other.sd) == FIRMWARE, "an export keeps the reader's firmware.txt",
          os.listdir(os.path.join(other.sd, "anki")))
    # The reader's clock is trusted: another day on the reader (another time zone) is no question.
    json.dump({**st, "day": st["day"] - 1}, open(os.path.join(s.sd, "anki", "state.json"), "w"))
    checks.before_sync(s.col, s.sd, s.state)
    check(s.col.db.scalar("select count() from revlog") == 0 and os.path.exists(os.path.join(s.sd, "anki", "reviews.log")),
          "another day on the reader: the checks pass, nothing merged yet")
    for off, allowed in ((200, True), (-200, True), (400, False), (-int(time.time()), False)):
        try:
            checks.before_sync(s.col, s.sd, s.state, FIRMWARE, clock_offset=off)
            check(allowed, f"Wi-Fi: the reader's clock {off} s off: goes on (refused only past 5 minutes, as Anki)")
        except checks.StopSync as e:
            check(not allowed and "clock is not set" in str(e), f"Wi-Fi: the reader's clock {off} s off: refused", e)
    # Unreadable files.
    open(os.path.join(s.sd, "anki", "state.json"), "w").write("{cut")
    checks.before_sync(s.col, s.sd, s.state)
    check(True, "a damaged state.json (today's counts only) does not stop the sync")
    good = open(os.path.join(s.sd, "anki", "export.json")).read()
    open(os.path.join(s.sd, "anki", "export.json"), "w").write(good[:50])
    try:
        checks.before_sync(s.col, s.sd, s.state)
        check(False, "an unreadable export.json did not stop the sync")
    except checks.StopSync as e:
        check("cannot be read" in str(e), "unreadable export.json: stops", e)
    open(os.path.join(s.sd, "anki", "export.json"), "w").write(good)
    open(os.path.join(s.sd, "anki", "reviews.log"), "a").write(f"Q,{s.rep.export_id},9,1\n")
    try:
        checks.before_sync(s.col, s.sd, s.state)
        check(False, "a log of a newer firmware did not stop the sync")
    except checks.StopSync as e:
        check("Update the add-on" in str(e), "a log with records of a newer firmware: stops", e)

    # 4. The collection rolled back after a merge (a backup restored): the kept log
    # holds reviews Anki no longer has.
    from testclock import Collection

    def rolled_back() -> tuple[Setup, list[str]]:
        s = Setup()
        s.col.close()
        shutil.copy(os.path.join(s.tmp, "c.anki2"), os.path.join(s.tmp, "before.anki2"))
        s.col = Collection(os.path.join(s.tmp, "c.anki2"))
        s.reader_answers([s.cids[0], s.cids[1]])
        s.merge()
        check(missing_reviews(s.col, s.state) == (0, []) and s.why() == [], "after the merge: nothing lost, nothing to send")
        exporter.finish_sync(s.sd)  # the sync ended: the log left the reader
        s.col.close()
        shutil.copy(os.path.join(s.tmp, "before.anki2"), os.path.join(s.tmp, "c.anki2"))
        s.col = Collection(os.path.join(s.tmp, "c.anki2"))
        n, paths = missing_reviews(s.col, s.state)
        check(n == 2 and len(paths) == 1, "collection restored from before the merge: 2 reviews are missing", (n, paths))
        return s, paths

    s, paths = rolled_back()
    rep = s.merge(readd=paths)  # "Add them again"
    got = fmt.akcard_from_card(s.col.get_card(s.cids[0]))
    want = readerstate.record(readerstate.load(s.state, s.rep.export_id)["cards"][str(s.cids[0])])
    check(rep.readded == 2 and rep.reviews == 2 and rep.applied == 2 and fmt.same_schedule(got, want),
          "added again: the reviews and the reader's card states are back", rep)
    check(s.col.decks.get(s.did)["newToday"][1] == 2, "and counted for today again", s.col.decks.get(s.did)["newToday"])
    check(missing_reviews(s.col, s.state) == (0, []) and s.why() == [], "nothing missing, nothing to send", s.why())
    s, paths = rolled_back()
    readerstate.decline(paths)  # "Do not add"
    check(missing_reviews(s.col, s.state) == (0, []), "declined: not asked again")
    check(os.path.exists(paths[0][:-4] + ".declined.log"), "the declined log is still kept")
    s.merge()
    why = s.why()
    check(any("cards added or changed" in w for w in why), "declined: Anki's (older) state goes to the reader", why)

    # 4b. Everything the reader recorded comes back after a rollback: its answers, the notes it
    # deleted and its flags. A log still on the reader (its send stopped) never blocks the sync.
    for still_on_reader in (False, True):
        s = Setup()
        s.col.close()
        shutil.copy(os.path.join(s.tmp, "c.anki2"), os.path.join(s.tmp, "before.anki2"))
        s.col = Collection(os.path.join(s.tmp, "c.anki2"))
        gone_nid, flagged = s.col.get_card(s.cids[2]).nid, s.cids[1]
        s.reader_answers([s.cids[0]], extra=f"D,{{id}},{{seq}},{gone_nid},{int(time.time() * 1000)}\n")
        s.reader_answers([], extra=f"F,{{id}},{{seq}},{flagged},1,{int(time.time() * 1000)}\n")
        s.merge()
        if not still_on_reader:
            exporter.finish_sync(s.sd)
        s.col.close()
        shutil.copy(os.path.join(s.tmp, "before.anki2"), os.path.join(s.tmp, "c.anki2"))
        s.col = Collection(os.path.join(s.tmp, "c.anki2"))
        n, paths = missing_reviews(s.col, s.state)
        where = "the log still on the reader" if still_on_reader else "the log taken off the reader"
        rep = s.merge(readd=paths)
        check(n == 1 and rep.readded == 1 and not s.col.db.scalar("select 1 from notes where id = ?", gone_nid)
              and s.col.get_card(flagged).user_flag() == 1,
              f"rolled back, {where}, added again: the answer, the note deletion and the flag are back", rep)
        if still_on_reader:
            s.col.close()
            shutil.copy(os.path.join(s.tmp, "before.anki2"), os.path.join(s.tmp, "c.anki2"))
            s.col = Collection(os.path.join(s.tmp, "c.anki2"))
            s.merge()  # "Don't add": the log on the reader still merges, its deletion again
            check(not s.col.db.scalar("select 1 from notes where id = ?", gone_nid),
                  "rolled back again, not added: the reader's log merges, its note deletion wins again")
    # A flag the reader cleared in a later log (only a flag: that log is not offered again)
    # is not brought back by the earlier log.
    s = Setup()
    s.col.close()
    shutil.copy(os.path.join(s.tmp, "c.anki2"), os.path.join(s.tmp, "before.anki2"))
    s.col = Collection(os.path.join(s.tmp, "c.anki2"))
    flagged = s.cids[1]
    s.reader_answers([s.cids[0]], extra=f"F,{{id}},{{seq}},{flagged},1,{int(time.time() * 1000)}\n")
    s.merge()
    exporter.finish_sync(s.sd)
    time.sleep(1.1)
    s.reader_answers([], extra=f"F,{{id}},{{seq}},{flagged},0,{int(time.time() * 1000)}\n")
    s.merge()
    exporter.finish_sync(s.sd)
    s.col.close()
    shutil.copy(os.path.join(s.tmp, "before.anki2"), os.path.join(s.tmp, "c.anki2"))
    s.col = Collection(os.path.join(s.tmp, "c.anki2"))
    n, paths = missing_reviews(s.col, s.state)
    s.merge(readd=paths)
    check(len(paths) == 1 and s.col.get_card(flagged).user_flag() == 0 and s.why() == [],
          "rolled back, added again: a flag the reader cleared later stays cleared", (paths, s.why()))

    # 5. Logs and backups are kept to a number.
    s = Setup()
    for i in range(5):
        s.reader_answers([s.cids[i % 4]])
        s.merge(keep_logs=3)
        exporter.finish_sync(s.sd)
    logs = sorted(os.listdir(os.path.join(s.state, "logs")))
    check(len(logs) == 3 and all(s.rep.export_id in n for n in logs), "merged logs: the newest keep_logs stay", logs)
    for i in range(readerstate.KEEP_LOGS + 3):
        readerstate.archive_log(s.state, "c", "e", f"A,line {i}\n")
        os.utime(os.path.join(s.state, "logs"), None)
    check(len(os.listdir(os.path.join(s.state, "logs"))) == readerstate.KEEP_LOGS == 30, "by default 30 logs")
    folder = backup.collection_backup_folder(os.path.join(s.tmp, "backups"))
    os.makedirs(folder)
    for i in range(34):
        name = f"backup-2026-12-{1 + i // 24:02d}-{i % 24:02d}.00.00.colpkg"
        open(os.path.join(folder, name), "w").close()
        os.utime(os.path.join(folder, name), (1_800_000_000 + i, 1_800_000_000 + i))
    open(os.path.join(os.path.dirname(folder), "backup-anki-own.colpkg"), "w").close()
    gone = backup.prune_collection_backups(folder)
    left = sorted(os.listdir(folder))
    check(len(left) == backup.KEEP_BACKUPS == 30 and len(gone) == 4 and left[0] == "backup-2026-12-01-04.00.00.colpkg",
          "collection backups: the newest 30 of the add-on's own stay", (len(left), gone))
    check(os.path.exists(os.path.join(os.path.dirname(folder), "backup-anki-own.colpkg")), "Anki's own backups are not touched")

    # 6. Taking over from miniAnki 1.0.x: a file layout 4 export with a merged log on the
    # reader, its snapshot on the computer and the merge record in the collection.
    s = Setup()
    old_id = "0123456789abcdef"
    sd = os.path.join(s.tmp, "old-sd")
    anki = os.path.join(sd, "anki")
    os.makedirs(os.path.join(anki, "media"))
    now = int(time.time() * 1000)
    snap_cards, recs = {}, b""
    for i, cid in enumerate(s.cids):
        card = s.col.get_card(cid)
        ak = fmt.akcard_from_card(card)
        recs += fmt.record_bytes(ak, card.nid, 0, 0, 0, card.mod, card.ord)
        snap_cards[str(cid)] = {"mod": card.mod, "rec": fmt.akcard_bytes(ak).hex()}  # all a 1.0.0 snapshot holds
    new_export = read(s.sd, "export.json")
    old_export = {**{k: v for k, v in new_export.items() if k != "decks"}, "version": 4, "export_id": old_id,
                  "decks": [{"id": s.did, "name": "T", "mistakes": [], "preset": 0, "first": 0, "count": 4,
                             "new_done": 0, "rev_done": 0, "new_limit": None, "rev_limit": None,
                             "new_limit_today": None, "rev_limit_today": None}]}
    json.dump(old_export, open(os.path.join(anki, "export.json"), "w"))
    open(os.path.join(anki, "cards.bin"), "wb").write(recs)
    open(os.path.join(anki, "text.bin"), "wb").write(b"\0" * 48)
    open(os.path.join(anki, "media", "0123456789abcdef.png"), "wb").write(b"png")
    json.dump({"export_id": old_id, "seq": 1, "day": new_export["today"], "decks": [{"new": 1, "rev": 0, "mistakes": []}]},
              open(os.path.join(anki, "state.json"), "w"))
    os.makedirs(os.path.join(s.state, "exports"))
    json.dump({"export": old_export, "cards": snap_cards, "notes": {}, "notetypes": {}, "converter": "x", "media": {}},
              open(os.path.join(s.state, "exports", old_id + ".json"), "w"))
    # 1.0.x merged the reader's first answer of card 0: Anki has it, the log stayed on the reader.
    import ctypes as C
    from x4proanki import akffi
    lib = akffi.load_lib()
    cfg, cutoff = fmt.akconfig(old_export["presets"][0]), fmt.akcutoff(old_export)

    def answered(card: akffi.AkCard, seq: int, at: int) -> tuple[akffi.AkCard, str]:
        t = akffi.AkTiming()
        lib.h_timing(C.byref(cutoff), at // 1000, -time.localtime(at // 1000).tm_gmtoff // 60, C.byref(t))
        out, rl = akffi.AkCard(), akffi.AkRevlog()
        assert lib.h_answer(C.byref(card), C.byref(cfg), C.byref(t), 3, at, 3000, C.byref(out), C.byref(rl)) == 0
        return out, log_line(old_id, seq, 3, at, 3000, out, rl)

    c0 = fmt.akcard_from_card(s.col.get_card(s.cids[0]))
    c0_first, line1 = answered(c0, 1, now - 60000)
    open(os.path.join(anki, f"reviews.merged-{old_id}-1.log"), "w").write(line1)
    card = s.col.get_card(s.cids[0])
    fmt.apply_akcard_to_card(c0_first, card)
    s.col.update_card(card)
    p = line1.strip().split(",")
    s.col.db.execute("insert into revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) values (?,?,?,?,?,?,?,?,?)",
                     now - 60000, s.cids[0], -1, 3, int(p[21]), int(p[22]), int(p[23]), 3000, int(p[24]))
    s.col.set_config("x3anki_merged", {old_id: {"seq": 1, "mods": {str(s.cids[0]): card.mod}, "flags": {},
                                               "rq": {str(s.cids[0]): c0_first.queue}, "merged_at": int(time.time())}})
    # Since then on the reader: card 0 again, card 1, and a flag on card 2.
    _c0_second, line2 = answered(c0_first, 2, now + 1000)
    _c1, line3 = answered(fmt.akcard_from_card(s.col.get_card(s.cids[1])), 3, now + 2000)
    open(os.path.join(anki, "reviews.log"), "w").write(line2 + line3 + f"F,{old_id},4,{s.cids[2]},1,{now + 3000}\n")
    # The sync, as the add-on runs it.
    restore_interrupted(sd)
    checks.before_sync(s.col, sd, s.state)
    rd = readerdecks.read(s.col, sd)
    check(rd.roots == [s.did], "1.0.x export: its decks are read", rd)
    rep = merge_log(s.col, sd, s.state)
    check(rep.reviews == 2 and rep.applied == 3 and rep.flags == 1 and rep.skipped_already_merged == 0,
          "1.0.x log merged with the 1.0.x snapshot as the reader's state", rep)
    check(s.col.db.scalar("select count() from revlog") == 3 and s.col.get_card(s.cids[2]).user_flag() == 1,
          "its reviews and flag are in Anki, none twice")
    check(rep.studied_today == 1, "counted today: the new card (card 0's second answer was a learning step)", rep)
    check(s.col.get_config("x3anki_merged", None) is None, "the merge record is gone from the collection")
    ch = compare(s.col, sd, s.state, rd.roots, rd.excluded)
    check(ch.full and ch.reasons == ["the reader's export is in an older format"], "the decks are made again whole", ch.reasons)
    export_decks(s.col, rd.roots, sd, s.state, excluded=rd.excluded, changes=ch)
    check(sorted(os.listdir(anki)) == ["decks", "export.json", "state.json"] and read(sd, "export.json")["version"] == 5,
          "the card holds the new layout only", sorted(os.listdir(anki)))
    logs = os.listdir(os.path.join(s.state, "logs"))
    check(f"legacy-reviews.merged-{old_id}-1.log" in logs and any(old_id in n and n[0].isdigit() for n in logs),
          "the 1.0.x merged log and the new one are kept on the computer", logs)
    check(not os.path.exists(os.path.join(s.state, "exports", old_id + ".json")), "the 1.0.x snapshot is dropped")
    check(missing_reviews(s.col, s.state) == (0, []) and export_decks is not None
          and exporter.export_needed(s.col, sd, s.state, rd.roots, rd.excluded) == [], "and the reader is up to date")

    # 6b. The same from an export made by the 1.0.0 add-on itself (its code, from this
    # repository's history): on the reader a note is deleted, a flag set and one cleared,
    # a card answered, and a subdeck deleted with an answer in it. The first 1.1.0 sync
    # merges all of it; the deleted deck takes its answer with it, as on a 1.0.0 reader.
    for files in ("the card's files", "without cards.bin (the collection tells note, deck and flag)"):
        old = made_by_1_0_0(tempfile.mkdtemp())
        if old is None:
            print("skip the 1.0.0 add-on is not in this repository's history")
            break
        col, sd, state = Collection(old["collection"]), old["sd"], old["state"]
        t, sub = old["cids"], old["sub_cids"]
        snap = json.load(open(os.path.join(state, "exports", old["export_id"] + ".json")))
        check(sorted(next(iter(snap["cards"].values()))) == ["mod", "rec"], "the 1.0.0 snapshot holds mod and rec only")
        reader = Reader1_0(sd)
        reader.answer(t[1])
        reader.delete_note(col.get_card(t[0]).nid)
        reader.flag(t[3], False)  # flagged in Anki before the export
        reader.flag(t[2], True)
        reader.answer(sub[0])
        reader.delete_deck("T::S")
        reader.write()
        if files.startswith("without"):
            os.remove(os.path.join(sd, "anki", "cards.bin"))
        restore_interrupted(sd)
        checks.before_sync(col, sd, state)
        rd = readerdecks.read(col, sd)
        check(rd.roots == [old["did"]] and rd.excluded == [old["sub_did"]], f"{files}: T is on the reader, T::S deleted there", rd)
        nid0 = col.get_card(t[0]).nid
        rep = merge_log(col, sd, state)
        check(rep.reviews == 1 and rep.notes_deleted == 1 and rep.flags == 2, f"{files}: the 1.0.0 reader's log is merged", rep)
        check(not col.db.scalar("select 1 from notes where id = ?", nid0), "the note deleted on the reader is deleted in Anki")
        check(col.get_card(t[1]).reps == 1 and col.db.scalar("select count() from revlog where cid = ?", t[1]) == 1,
              "the answer is in Anki")
        check(col.get_card(t[2]).user_flag() == 1 and col.get_card(t[3]).user_flag() == 0,
              "the flag set on the reader is set, the one cleared there is cleared",
              (col.get_card(t[2]).user_flag(), col.get_card(t[3]).user_flag()))
        check(not col.db.scalar("select count() from revlog where cid = ?", sub[0]) and col.get_card(sub[0]).reps == 0,
              "the answer in the deck deleted on the reader is dropped with it")
        ch = compare(col, sd, state, rd.roots, rd.excluded)
        export_decks(col, rd.roots, sd, state, excluded=rd.excluded, changes=ch)
        new = read(sd, "export.json")
        check(ch.full and [d["name"] for d in new["decks"]] == ["T"] and new["version"] == 5
              and exporter.export_needed(col, sd, state, rd.roots, rd.excluded) == [],
              "the reader gets T in the new layout, without T::S", [d["name"] for d in new["decks"]])
        col.close()

    # 7. An export interrupted while it is swapped in.
    s = Setup()
    note = s.col.get_card(s.cids[0]).note()
    note["Back"] = "edited"
    s.col.update_note(note)
    old = read(s.sd, "export.json")["export_id"]
    real_commit = exporter._commit

    def dies_at_once(_root):
        raise OSError("card pulled out")

    exporter._commit = dies_at_once
    try:
        export_decks(s.col, [s.did], s.sd, s.state, changes=compare(s.col, s.sd, s.state, [s.did], []))
    except OSError:
        pass
    exporter._commit = real_commit
    check(read(s.sd, "export.json")["export_id"] == old and os.path.exists(os.path.join(s.sd, "anki", "export.json.new")),
          "stopped before the swap: the old export is whole")
    restore_interrupted(s.sd)
    left = [n for dp, ds, fs in os.walk(s.sd) for n in ds + fs if n.endswith(".new")]
    check(read(s.sd, "export.json")["export_id"] == old and not left and s.why() != [],
          "what was prepared is dropped; the next sync makes it again", left)
    exporter._commit = dies_at_once
    try:
        export_decks(s.col, [s.did], s.sd, s.state, changes=compare(s.col, s.sd, s.state, [s.did], []))
    except OSError:
        pass
    exporter._commit = real_commit
    prepared = read(s.sd, "export.json.new")["export_id"]
    os.remove(os.path.join(s.sd, "anki", "export.json"))  # the swap had begun
    try:
        readerdecks.read(s.col, s.sd)
        check(False, "a half-swapped card was read as empty")
    except readerdecks.ReaderDecksError:
        pass
    restore_interrupted(s.sd)
    check(read(s.sd, "export.json")["export_id"] == prepared and s.why() == [],
          "stopped during the swap: the next sync finishes it", s.why())

    # Stopped later in the swap, after the new state.json went in: finished as well.
    note["Back"] = "edited again"
    s.col.update_note(note)
    exporter._commit = dies_at_once
    try:
        export_decks(s.col, [s.did], s.sd, s.state, changes=compare(s.col, s.sd, s.state, [s.did], []))
    except OSError:
        pass
    exporter._commit = real_commit
    prepared = read(s.sd, "export.json.new")["export_id"]
    os.remove(os.path.join(s.sd, "anki", "export.json"))
    os.replace(os.path.join(s.sd, "anki", "state.json.new"), os.path.join(s.sd, "anki", "state.json"))
    restore_interrupted(s.sd)
    check(read(s.sd, "export.json")["export_id"] == prepared == read(s.sd, "state.json")["export_id"]
          and s.why() == [], "stopped after state.json was swapped in: finished, with that state.json", s.why())

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
