"""The merge against Anki's own sync (docs/DESIGN.md section 6, "병합 규칙").

Every scenario runs twice from the same collection:
- with Anki's sync: the reader is a second Anki collection that does the reader's
  actions, and the two sync through Anki's sync server (python -m anki.syncserver);
- with miniAnki: the collection is exported to an SD card folder, a simulated reader
  (ankicore, as the firmware) does the same actions, and the add-on merges its log.
The cards (schedule, queue, flag), the review history and the deck's today counts must
come out the same. Run with the Anki oracle venv:
    python tools/test_anki_sync.py
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from testclock import Collection  # noqa: E402

from anki.scheduler.v3 import CardAnswer  # noqa: E402
from test_merge import Reader  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """Anki's sync server, one user."""

    def __init__(self, base: str):
        self.port = free_port()
        env = {**os.environ, "SYNC_USER1": "u:p", "SYNC_BASE": base, "SYNC_HOST": "127.0.0.1",
               "SYNC_PORT": str(self.port), "RUST_LOG": "error"}
        self.proc = subprocess.Popen([sys.executable, "-m", "anki.syncserver"], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        self.endpoint = f"http://127.0.0.1:{self.port}/"

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait()


def sync(col, server: Server, full: str | None = None) -> None:
    """A normal sync; `full`: "upload" or "download" for the first one."""
    auth = col.sync_login("u", "p", server.endpoint)
    out = col.sync_collection(auth, False)
    if full:
        col.close_for_full_sync()
        col.full_upload_or_download(auth=auth, server_usn=out.server_media_usn, upload=full == "upload")
        col.reopen(after_full_sync=True)
        return
    assert out.required in (out.NO_CHANGES, out.NORMAL_SYNC), out.required


def answer(col, cid: int) -> None:
    card = col.get_card(cid)
    card.start_timer()
    col.sched.answer_card(col.sched.build_answer(card=card, states=col._backend.get_scheduling_states(cid),
                                                 rating=CardAnswer.GOOD))


def base_collection(path: str, bury_new: bool, bury_rev: bool = False) -> tuple[list[int], int]:
    """Deck T: two notes with two cards each (siblings), cards 2 and 3 (the second note)
    reviews due today; deck O, empty, for cards moved in Anki."""
    col = Collection(path)
    did = col.decks.id("T")
    col.decks.id("O")
    conf = col.decks.config_dict_for_deck_id(did)
    conf["new"]["bury"] = bury_new
    conf["rev"]["bury"] = bury_rev
    col.decks.update_config(conf)
    m = col.models.by_name("Basic (and reversed card)")
    for i in range(2):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"f{i}", f"b{i}"
        col.add_note(n, did)
    cids = sorted(col.find_cards('"deck:T"'))
    col.db.execute("update cards set type = 2, queue = 2, due = ?, ivl = 5, factor = 2500, reps = 3 where id in (?, ?)",
                   col.sched.today, cids[2], cids[3])
    col.close()
    return cids, did


def run(name: str, actions: list[tuple], bury_new: bool = False, bury_rev: bool = False) -> None:
    """`actions`, in time order, each on the card at that place of the deck's sorted card ids:
    ("reader", i, bury kinds), ("reader_flag", i, on), ("reader_delete", i) (its note),
    ("anki", i), ("anki_flag", i, colour), ("anki_unbury", i), ("anki_bury", i), ("anki_edit", i),
    ("anki_move", i) (to deck O), ("anki_delete", i) (its note)."""
    tmp = tempfile.mkdtemp(prefix="ankisync-")
    server = Server(os.path.join(tmp, "server"))
    try:
        base = os.path.join(tmp, "base.anki2")
        cids, did = base_collection(base, bury_new, bury_rev)
        for n in ("a1", "a2"):
            shutil.copy(base, os.path.join(tmp, n + ".anki2"))
        a1, a2 = Collection(os.path.join(tmp, "a1.anki2")), Collection(os.path.join(tmp, "a2.anki2"))
        b = Collection(os.path.join(tmp, "b.anki2"))
        sync(a1, server, full="upload")  # Anki's world: the reader is b, a copy of a1
        sync(b, server, full="download")
        sd, state = os.path.join(tmp, "sd"), os.path.join(tmp, "state")
        export_decks(a2, [did], sd, state)  # miniAnki's world: the reader is the SD card folder
        reader = Reader(sd)
        buried: list[tuple[int, int]] = []
        for act in actions:
            time.sleep(1.1)  # every change at its own second, as card times are seconds
            kind, cid = act[0], cids[act[1]]
            if kind == "reader":
                answer(b, cid)  # the same answer at the same moment (the revlog id is its time)
                reader.answer(cid, 3, b.db.scalar("select max(id) from revlog where cid = ?", cid))
                if act[2]:
                    buried.append((a2.get_card(cid).nid, act[2]))
            elif kind == "reader_flag":
                b.set_user_flag_for_cards(1 if act[2] else 0, [cid])
                reader.seq += 1
                reader.lines.append(f"F,{reader.export_id},{reader.seq},{cid},{int(act[2])},{int(time.time() * 1000)}\n")
            elif kind == "reader_delete":
                nid = b.get_card(cid).nid
                b.remove_notes([nid])
                reader.seq += 1
                reader.lines.append(f"D,{reader.export_id},{reader.seq},{nid},{int(time.time() * 1000)}\n")
            elif kind == "anki_edit":
                for col in (a1, a2):
                    note = col.get_card(cid).note()
                    note["Back"] = "edited in Anki"
                    col.update_note(note)
            elif kind == "anki_move":
                for col in (a1, a2):
                    col.set_deck([cid], col.decks.id("O"))
            elif kind == "anki_delete":
                for col in (a1, a2):
                    col.remove_notes([col.get_card(cid).nid])
            elif kind == "anki":
                answer(a1, cid)
                answer(a2, cid)
            elif kind == "anki_flag":
                a1.set_user_flag_for_cards(act[2], [cid])
                a2.set_user_flag_for_cards(act[2], [cid])
            elif kind == "anki_unbury":
                a1.sched.unbury_cards([cid])
                a2.sched.unbury_cards([cid])
            elif kind == "anki_bury":
                a1.sched.bury_cards([cid], manual=True)
                a2.sched.bury_cards([cid], manual=True)
        time.sleep(1.1)
        sync(b, server)  # the reader's changes reach the server, then Anki's collection
        sync(a1, server)
        reader.write(bury=buried)
        merge_log(a2, sd, state)

        def card(col, cid):
            c = col.get_card(cid)
            return (c.type, c.queue, c.due, c.ivl, c.factor, c.reps, c.lapses, c.flags & 7)

        def counts(col):
            return [tuple(d[k][1] if d[k][0] == col.sched.today else 0 for k in ("newToday", "revToday"))
                    for d in (col.decks.get(did), col.decks.get(col.decks.id("O")))]

        alive = [(a1.db.scalar("select 1 from cards where id = ?", c), a2.db.scalar("select 1 from cards where id = ?", c))
                 for c in cids]
        check(all(x == y for x, y in alive), f"{name}: the cards that are left", alive)
        cids = [c for c, (x, y) in zip(cids, alive) if x and y]
        same = all(card(a1, c) == card(a2, c) for c in cids)
        check(same, f"{name}: the cards", [(card(a1, c), card(a2, c)) for c in cids if card(a1, c) != card(a2, c)])
        hist = [(a1.db.scalar("select count() from revlog where cid = ?", c),
                 a2.db.scalar("select count() from revlog where cid = ?", c)) for c in cids]
        check(all(x == y for x, y in hist), f"{name}: the review history", hist)
        check(counts(a1) == counts(a2), f"{name}: today's counts (new, review) of T and O", (counts(a1), counts(a2)))
        for col in (a1, a2, b):
            col.close()
    finally:
        server.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    run("the reader answers one card", [("reader", 0, 0)])
    # cids are sorted: notes 0 and 1 have cards (0, 1) and (2, 3); card 2 is a due review.
    run("both answer other cards, the reader last", [("anki", 2, 0), ("reader", 0, 0)])
    run("both answer other cards, Anki last", [("reader", 0, 0), ("anki", 2, 0)])
    run("the same card, Anki last", [("reader", 2, 0), ("anki", 2, 0)])
    run("the same card, the reader last", [("anki", 2, 0), ("reader", 2, 0)])
    run("a sibling buried by the reader's answer", [("reader", 0, 1)], bury_new=True)
    run("that sibling unburied in Anki afterwards", [("reader", 0, 1), ("anki_unbury", 1)], bury_new=True)
    run("buried by hand in Anki after the reader's answer", [("reader", 2, 0), ("anki_bury", 2)])
    run("a flag set on the reader", [("reader_flag", 0, True)])
    run("Anki's flag colour against the reader's flag cleared", [("anki_flag", 0, 4), ("reader_flag", 0, False)])
    run("the reader answers, then Anki moves that card to another deck", [("reader", 2, 0), ("anki_move", 2)])
    run("the reader answers, then Anki deletes that note", [("reader", 2, 0), ("anki_delete", 2)])
    run("Anki answers a sibling, then the reader's answer buries it",
        [("anki", 3, 0), ("reader", 2, 2)], bury_rev=True)
    run("Anki flags a sibling, then the reader's answer buries it",
        [("anki_flag", 1, 3), ("reader", 0, 1)], bury_new=True)
    run("a note deleted on the reader", [("reader", 0, 0), ("reader_delete", 2)])
    run("a note deleted on the reader, edited in Anki afterwards", [("reader_delete", 2), ("anki_edit", 2)])
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
