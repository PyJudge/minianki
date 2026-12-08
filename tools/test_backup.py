"""Backups of the reader (addon/x4proanki/backup.py): one per export, kept to a number,
files shared between backups; a backup put back on an SD card folder and over Wi-Fi
(also when the send dies part-way), with this computer's record of the reader set to
what was restored so the next sync compares rightly.

    QT_QPA_PLATFORM=offscreen python tools/test_backup.py      (Anki oracle venv)
"""

from __future__ import annotations

import glob
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge import Reader, reader_cards  # noqa: E402
from test_resend import Setup  # noqa: E402
from test_wifi import FakeReader, loadable, tree  # noqa: E402
from x4proanki import backup, fmt, readerstate, wifi  # noqa: E402
from x4proanki.exporter import compare, export_decks  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402

ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def with_image() -> Setup:
    """Deck T: four notes, one with an image."""
    from PyQt6.QtGui import QImage
    from x4proanki import fontgen
    fontgen.ensure_app()
    s = Setup()
    img = QImage(40, 20, QImage.Format.Format_RGB32)
    img.fill(0x808080)
    img.save(os.path.join(s.col.media.dir(), "pic.png"), "PNG")
    note = s.col.get_card(s.cids[0]).note()
    note["Back"] = "a <img src=pic.png>"
    s.col.update_note(note)
    time.sleep(1.1)
    s.export()
    return s


def sync(s: Setup, root: str, keep: int = backup.KEEP_READER_BACKUPS):
    """Merge, compare, and (after a backup of what the reader has) export what changed: as the add-on."""
    merge_log(s.col, root, s.state)
    ch = compare(s.col, root, s.state, [s.did], [])
    if not ch:
        return None
    saved = backup.save_reader(root, s.state, keep)
    s.rep = export_decks(s.col, [s.did], root, s.state, changes=ch)
    return saved


def edit(s: Setup, cid: int, text: str) -> None:
    note = s.col.get_card(cid).note()
    note["Front"] = text
    s.col.update_note(note)


def main() -> int:
    # 1. One backup per export, made before a sync replaces it; the newest N stay.
    s = with_image()
    first_id = s.rep.export_id
    reader = Reader(s.sd)
    reader.answer(s.cids[1], 3, int(time.time() * 1000) + 1000)
    reader.write()
    answered = bytes(reader.cards[s.cids[1]])
    deck = os.path.join(s.sd, "anki", "decks", str(s.did))
    cards_bin = bytearray(open(os.path.join(deck, "cards.bin"), "rb").read())
    order = readerstate.load(s.state, first_id)["decks"][str(s.did)]["cards"]
    at = order.index(s.cids[1]) * fmt.RECORD_SIZE
    cards_bin[at:at + len(answered)] = answered  # the reader rewrote the answered card's record
    open(os.path.join(deck, "cards.bin"), "wb").write(cards_bin)
    edit(s, s.cids[2], "edited 1")
    b1 = sync(s, s.sd, keep=3)
    info = json.load(open(os.path.join(b1, "backup.json")))
    check(b1 and b1.endswith("-" + first_id) and info["decks"] == ["T"] and info["cards"] == 4
          and info["export_id"] == first_id, "a backup of the export that was on the reader", info)
    check(tree(b1, "anki")[os.path.join("anki", "decks", str(s.did), "cards.bin")] == bytes(cards_bin),
          "it holds the reader's cards as they were (the answer included)")
    check(not any("reviews" in k for k in tree(b1)), "the merged log is not part of it")
    check(backup.save_reader(s.sd, s.state) != b1 and len(backup.reader_backups(s.state)) == 2,
          "the new export gets its own backup; one per export")
    check(backup.save_reader(s.sd, s.state) == next(b["path"] for b in backup.reader_backups(s.state)
                                                    if b["export_id"] == s.rep.export_id), "asked twice: the same backup")
    made = [b1]
    for i in range(3):
        edit(s, s.cids[2], f"edited {i + 2}")
        time.sleep(1.1)  # backup names carry the second they were made
        made.append(sync(s, s.sd, keep=3))
    kept = backup.reader_backups(s.state)
    check(len(kept) == 3 and [b["path"] for b in kept] == made[:0:-1], "the newest 3 stay, newest first",
          [b["path"] for b in kept])
    check(not os.path.exists(b1), "the oldest is removed")

    # 2. Files an earlier backup holds are shared: the image is one file on disk, the
    # cards (which the reader rewrites) are copied.
    def inode(b: str, name: str) -> int:
        return os.stat(glob.glob(os.path.join(b, "anki", "decks", str(s.did), "**", "*" + name), recursive=True)[0]).st_ino

    check(inode(made[-1], ".png") == inode(made[-2], ".png") and inode(made[-1], ".pxc") == inode(made[-2], ".pxc"),
          "an unchanged image is linked, not copied")
    check(inode(made[-1], "cards.bin") != inode(made[-2], "cards.bin"), "cards.bin is a copy of its own")

    # 3. Restore to an SD card folder: the card holds the backup's export; this computer's
    # record is the restored cards; the next sync makes what changed since.
    choice = kept[1]
    reader = Reader(s.sd)
    reader.answer(s.cids[3], 3, int(time.time() * 1000) + 5000)
    reader.write()
    rep = merge_log(s.col, s.sd, s.state)  # never lose answers: merged before the files are replaced
    check(rep.reviews == 1, "the answer still on the reader is merged first", rep)
    restored = backup.restore(choice["path"], s.sd, s.state)
    check(restored["export_id"] == choice["export_id"] and loadable(s.sd)[0] == choice["export_id"],
          "the card has the backup's export")
    want = {k: v for k, v in tree(choice["path"]).items() if k not in ("backup.json", "reader-state.json")}
    check(tree(s.sd) == want, "exactly the backup's files (decks, font, launcher), no log",
          sorted(set(tree(s.sd)) ^ set(want)))
    check(open(os.path.join(s.sd, "anki", fmt.FIRMWARE_FILE)).read().startswith("2.1.0-minianki"),
          "the reader's own firmware.txt stays")
    st = readerstate.load(s.state, choice["export_id"])
    on_card = reader_cards(s.sd)
    check(all(bytes(readerstate.record(st["cards"][str(c)])) == bytes(on_card[c]) for c in s.cids),
          "this computer's record of the reader is the restored cards")
    ch = compare(s.col, s.sd, s.state, [s.did], [])
    check(ch.decks == {s.did} and not ch.full and any("cards added or changed" in r for r in ch.reasons),
          "the next sync finds what changed since the backup", ch.reasons)
    sync(s, s.sd)
    check(compare(s.col, s.sd, s.state, [s.did], []).reasons == [], "and brings the reader up to date")

    # 3b. A restore never replaces a folder the add-on did not write, nor another reader
    # model's export: refused before anything is removed.
    own = os.path.join(s.tmp, "someone", "anki")
    os.makedirs(own)
    open(os.path.join(own, "collection.anki2"), "w").write("mine")
    try:
        backup.restore(choice["path"], os.path.dirname(own), s.state)
        check(False, "a folder with someone's own /anki took the backup")
    except backup.RestoreError as e:
        check("did not write" in str(e) and os.listdir(own) == ["collection.anki2"]
              and os.listdir(os.path.dirname(own)) == ["anki"], "someone's own /anki folder: refused, left as it is", e)
    x3 = os.path.join(s.tmp, "x3-card")
    export_decks(s.col, [s.did], x3, os.path.join(s.tmp, "x3-state"), device="x3")
    before = tree(x3)
    try:
        backup.restore(choice["path"], x3, s.state)
        check(False, "an X3's card took an X4 Pro's backup")
    except backup.RestoreError as e:
        check("X3" in str(e) and "X4 Pro" in str(e) and tree(x3) == before, "another reader model's card: refused", e)
    empty = os.path.join(s.tmp, "new-card")
    os.makedirs(os.path.join(empty, "anki"))
    backup.restore(choice["path"], empty, os.path.join(s.tmp, "other-state"))
    check(loadable(empty)[0] == choice["export_id"], "an empty /anki folder takes the backup")

    # 3c. Backups share files with the latest backup of the same reader model (another
    # model's images have other names); keep_reader_backups 0 makes none.
    def image_inode(b: str) -> int:
        return os.stat(glob.glob(os.path.join(b, "anki", "decks", "*", "*", "*.png"))[0]).st_ino

    time.sleep(1.1)
    mine = backup.save_reader(s.sd, s.state)
    time.sleep(1.1)
    backup.save_reader(x3, s.state)  # the X3's, made after
    edit(s, s.cids[2], "edited again")
    time.sleep(1.1)
    s.rep = export_decks(s.col, [s.did], s.sd, s.state)
    latest = backup.save_reader(s.sd, s.state)
    order = [b["device"] for b in backup.reader_backups(s.state)][:3]
    check(order == ["x4pro", "x3", "x4pro"] and image_inode(latest) == image_inode(mine),
          "the image is linked from the same model's last backup, past another model's", order)
    none = os.path.join(s.tmp, "no-backups")
    check(backup.save_reader(s.sd, none, keep=0) is None and not os.path.exists(none),
          "keep_reader_backups 0: no backup is made")

    # 4. Restore over Wi-Fi: the send dies part-way (the reader then loads nothing rather
    # than a mix), is taken up again, and the reader ends with the backup whole.
    s = with_image()
    sd = os.path.join(s.tmp, "reader")
    os.makedirs(sd)
    FakeReader.sd, FakeReader.dead, FakeReader.die_after = sd, False, None
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeReader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dev = wifi.Device(f"127.0.0.1:{srv.server_port}", wait=0.05)
    staging = os.path.join(s.tmp, "staging")
    wifi.pull(dev, staging)
    s.rep = export_decks(s.col, [s.did], staging, s.state)
    wifi.push(dev, staging)
    first_id = s.rep.export_id
    note = s.col.new_note(s.col.models.by_name("Basic"))
    note["Front"], note["Back"] = "日本語", "かな"  # new characters: the next export has another font
    s.col.add_note(note, s.did)
    wifi.pull(dev, staging)
    b1 = sync(s, staging)
    wifi.push(dev, staging)
    check(b1 and loadable(sd)[0] == s.rep.export_id != first_id, "a second export is on the reader, the first backed up")
    reader = Reader(sd)
    reader.answer(s.cids[1], 3, int(time.time() * 1000) + 9000)
    reader.write()
    wifi.pull(dev, staging)
    rep = merge_log(s.col, staging, s.state)
    check(rep.reviews == 1, "restore over Wi-Fi: the reader's answer is merged first", rep)
    check(not wifi.resuming(staging, first_id), "no send of this backup is under way")
    backup.restore(b1, staging, s.state)
    wifi.forget_sent(staging)
    FakeReader.uploads, FakeReader.die_after = [], 4
    try:
        wifi.push(dev, staging)
        check(False, "a dead reader reported no error")
    except wifi.WifiError:
        pass
    eid, _font, _decks = loadable(sd)
    check(eid is None, "died part-way: the reader loads nothing, not old decks with another font", eid)
    check(not any(u.endswith((".png", ".pxc")) for u in FakeReader.uploads),
          "the image the reader already has is not sent again", FakeReader.uploads)
    FakeReader.dead = False
    wifi.pull(dev, staging)
    # Restore chosen again: the staging folder already holds this backup half sent, so it is
    # not put there anew (which would send every file again); the push sends the rest.
    check(wifi.resuming(staging, first_id) and not wifi.resuming(staging, s.rep.export_id),
          "the same backup, half sent: the send goes on")
    sent_before, FakeReader.uploads = set(FakeReader.uploads) - {"/anki/sending.json"}, []
    wifi.push(dev, staging)
    check(sent_before and not sent_before & set(FakeReader.uploads), "files sent before the reader died are not sent again",
          sorted(sent_before & set(FakeReader.uploads)))
    want = {k: v for k, v in tree(b1).items() if k not in ("backup.json", "reader-state.json")}
    check(loadable(sd)[0] == first_id and tree(sd) == want, "taken up again: the reader has the backup whole",
          sorted(set(tree(sd)) ^ set(want)))
    check(not wifi.resuming(staging, first_id), "sent whole: nothing is under way")
    check(not os.path.exists(os.path.join(sd, "anki", "reviews.log")), "its merged log is gone")
    wifi.pull(dev, staging)
    ch = compare(s.col, staging, s.state, [s.did], [])
    check(ch.decks == {s.did} and not ch.full, "the next sync finds what changed since the backup", ch.reasons)
    sync(s, staging)
    wifi.push(dev, staging)
    wifi.pull(dev, staging)
    check(compare(s.col, staging, s.state, [s.did], []).reasons == [] and tree(sd, "anki") == tree(staging, "anki"),
          "and brings the reader up to date")

    # 5. No backup of what is not whole: a Wi-Fi copy without the deck files (decks sent
    # from another computer), an older file layout.
    for name in os.listdir(os.path.join(staging, "anki", "decks")):
        os.remove(os.path.join(staging, "anki", "decks", name, "text.bin"))
    check(backup.save_reader(staging, s.state) is None, "a copy without the deck files is not backed up")
    srv.shutdown()

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
