"""The add-on's Tools menu command (Sync) over Wi-Fi, with a stand-in for Anki's
window (aqt) around a real collection and test_wifi.py's stand-in reader:

- the slow steps, waiting for the reader included, run off the main thread
  (QueryOp): no main-thread callback takes long, so Anki stays responsive;
- the progress window lists the steps done ("✓ Connected ...") above the current one;
- decks on the reader stay there when another one is added; a deck deleted on the
  reader (X line) leaves with its reviews not yet in Anki; a renamed deck follows;
- the summary says what happened, and the reviews reach Anki and the decks the reader;
- one installed add-on syncs an X3 and an X4 Pro in turn (the Device setting), and stops
  before reading anything when the reader on Wi-Fi is another model than the setting;
- before changing anything it stops on a reader whose firmware is another version, and
  asks on a reader whose clock counts another day; reviews the collection lost are
  offered again (add, do not add, or cancel the sync); "Restore the reader from a
  backup" puts an earlier export back, also after its send died part-way;
- Esc cancels converting and sending; a send that stopped is finished by the next sync;
- an SD card folder left by a send that did not finish can be written anew.

    python tools/test_addon_ui.py      (Anki oracle venv)
"""

from __future__ import annotations

import os
import queue
import sys
import tempfile
import threading
import time
import types
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_merge  # noqa: E402
from test_merge import Reader  # noqa: E402
from test_wifi import FakeReader  # noqa: E402

ok = True
MAIN = threading.get_ident()
main_queue: queue.Queue = queue.Queue()
op_threads: list[int] = []
labels: list[str] = []
infos: list[str] = []
warnings: list[str] = []
asked: list[str] = []
answers: list[bool] = []  # askUser answers in turn; True when empty
box_answers: list[str] = []  # the button pressed in each message box in turn ("Esc": closed); the first when empty
workers: list[threading.Thread] = []


def check(cond, msg):
    global ok
    print(("ok   " if cond else "FAIL ") + msg)
    ok &= bool(cond)


class QueryOp:
    """aqt.operations.QueryOp: op on a worker thread, success/failure back on the main thread."""

    def __init__(self, *, parent, op, success):
        self._op, self._success, self._failure = op, success, None

    def failure(self, fn):
        self._failure = fn
        return self

    def without_collection(self):
        return self

    def with_progress(self, label=None):
        self._label = label
        return self

    def run_in_background(self):
        mw.progress.start(label=self._label)
        fire_timers()  # Esc pressed as the step starts is seen before its work begins

        def work():
            op_threads.append(threading.get_ident())
            try:
                result = self._op(mw.col)
            except Exception as e:  # noqa: BLE001
                main_queue.put(lambda err=e: (mw.progress.finish(), self._failure(err)))
                return
            main_queue.put(lambda: (mw.progress.finish(), self._success(result)))

        workers.append(threading.Thread(target=work))
        workers[-1].start()


class Progress:
    cancel_at: str | None = None  # the user presses Esc while a step whose label holds this text runs

    def start(self, label=None, immediate=False):
        labels.append(label or "")

    def update(self, label=None, **_kw):
        assert threading.get_ident() == MAIN, "progress.update off the main thread"
        if label:
            labels.append(label)

    def finish(self):
        pass

    def want_cancel(self):
        return bool(Progress.cancel_at) and bool(labels) and Progress.cancel_at in labels[-1]


class Timer:
    """aqt.qt.QTimer: `timeout` holds the functions connected to it (qconnect); the
    test's main loop calls those of the running timers."""
    running: list = []

    def __init__(self, *_a):
        self.timeout = []

    def start(self, *_a):
        Timer.running.append(self)

    def stop(self):
        if self in Timer.running:
            Timer.running.remove(self)


def fire_timers() -> None:
    for t in list(Timer.running):
        for fn in t.timeout:
            fn()


class MessageBox:
    """aqt.qt.QMessageBox with buttons of its own: the test presses one by its text."""
    ButtonRole = types.SimpleNamespace(AcceptRole=0, DestructiveRole=1, RejectRole=2)
    shown: list[list[str]] = []  # the buttons of each box shown

    def __init__(self, *_a):
        self.buttons, self.escape, self.clicked, self.text = [], None, None, ""

    def setWindowTitle(self, _t):
        pass

    def setText(self, text):
        self.text = text

    def addButton(self, text, role):
        self.buttons.append(types.SimpleNamespace(text=text, role=role))
        return self.buttons[-1]

    def setEscapeButton(self, button):
        self.escape = button

    def setDefaultButton(self, _button):
        pass

    def exec(self):
        asked.append(self.text)
        MessageBox.shown.append([b.text for b in self.buttons])
        choice = box_answers.pop(0) if box_answers else self.buttons[0].text
        self.clicked = self.escape if choice == "Esc" else next(b for b in self.buttons if b.text == choice)

    def clickedButton(self):
        return self.clicked


class Mw:
    def __init__(self, col, addons):
        self.col = col
        self.progress = Progress()
        self.taskman = types.SimpleNamespace(run_on_main=main_queue.put)
        self.app = types.SimpleNamespace(processEvents=lambda: None)
        os.makedirs(os.path.join(addons, "backups"), exist_ok=True)  # Anki's profile always has one
        self.pm = types.SimpleNamespace(name="test", backupFolder=lambda: os.path.join(addons, "backups"))
        self.form = types.SimpleNamespace(menuTools=types.SimpleNamespace(addAction=lambda a: None))
        self.config = {}
        self.addonManager = types.SimpleNamespace(
            addonsFolder=lambda name: os.path.join(addons, name), getConfig=lambda name: dict(self.config),
            writeConfig=lambda name, cfg: self.config.update(cfg))

    def reset(self):
        pass


def install_fake_aqt():
    aqt = types.ModuleType("aqt")
    aqt.mw = mw
    ops = types.ModuleType("aqt.operations")
    ops.QueryOp = QueryOp
    qt = types.ModuleType("aqt.qt")
    for n in ("QAction", "QComboBox", "QDialog", "QDialogButtonBox", "QFileDialog", "QHBoxLayout", "QLabel",
              "QMessageBox", "Qt", "QTimer", "QTreeWidget", "QTreeWidgetItem", "QVBoxLayout"):
        setattr(qt, n, type(n, (), {"__init__": lambda self, *a, **k: None, "triggered": types.SimpleNamespace(
            connect=lambda fn: None)}))
    qt.QTimer, qt.QMessageBox = Timer, MessageBox
    qt.qconnect = lambda signal, fn: signal.append(fn)
    utils = types.ModuleType("aqt.utils")
    utils.askUser = lambda *a, **k: asked.append(a[0] if a else "") or (answers.pop(0) if answers else True)
    utils.showInfo = infos.append
    utils.showWarning = warnings.append
    utils.tooltip = lambda *a, **k: None
    sys.modules.update({"aqt": aqt, "aqt.operations": ops, "aqt.qt": qt, "aqt.utils": utils})


slowest_main = 0.0  # longest main-thread callback (the window stutters while one runs)


def run_main_loop(timeout=300, quiet=False):
    """Processes main-thread callbacks until a summary or warning is shown; `quiet`:
    until the command has nothing left to do (it ended without a message)."""
    global slowest_main
    end = time.time() + timeout
    while time.time() < end and not infos and not warnings:
        fire_timers()
        try:
            fn = main_queue.get(timeout=0.2)
        except queue.Empty:
            if quiet and not any(w.is_alive() for w in workers) and main_queue.empty():
                return
            continue
        t = time.time()
        fn()
        slowest_main = max(slowest_main, time.time() - t)


def main() -> int:
    global mw
    import json
    import shutil
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    m = col.models.by_name("Basic")
    did = col.decks.id("W")
    vid = col.decks.id("V")
    for i in range(3):
        for d in (did, vid):
            n = col.new_note(m)
            n["Front"], n["Back"] = f"q{d % 7}{i}", f"a{i}"
            col.add_note(n, d)
    cids = sorted(col.find_cards('"deck:W"'))
    vcids = sorted(col.find_cards('"deck:V"'))
    sd = os.path.join(tmp, "reader-sd")
    os.makedirs(sd)
    FakeReader.sd = sd
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeReader)
    # The reader joins the network 2.5 s after Sync starts: the add-on waits and tries again.
    threading.Timer(2.5, lambda: threading.Thread(target=srv.serve_forever, daemon=True).start()).start()

    mw = Mw(col, os.path.join(tmp, "addons"))
    install_fake_aqt()
    sys.modules.pop("x4proanki", None)  # loaded without aqt by test_wifi's import: load it again inside "Anki"
    import x4proanki as addon

    mw.config.update(wifi_host=f"127.0.0.1:{srv.server_port}")
    real_device = addon.Device  # as the add-on's, but a request the reader dropped is tried again at once
    addon.Device = lambda host, **kw: real_device(host, **{"wait": 0.05, **kw})
    shown: list[list[int]] = []  # the decks the window lists as on the reader, each sync
    pick: list[int] = []

    def pick_decks(on_reader):
        shown.append(list(on_reader))
        return list(pick)

    addon._pick_decks = pick_decks
    addon._pick_target = lambda *a: "wifi"

    def sync(add: list[int], quiet: bool = False) -> None:
        pick[:] = add
        infos.clear()
        warnings.clear()
        labels.clear()
        op_threads.clear()
        addon.on_sync()
        run_main_loop(quiet=quiet)

    def restore() -> None:
        infos.clear()
        warnings.clear()
        labels.clear()
        addon.on_restore()
        run_main_loop()

    # 0. Restore before any backup was made: said at once, before the reader is looked for.
    restore()
    check(len(warnings) == 1 and "There is no backup" in warnings[0] and not labels and FakeReader.requests == 0,
          f"no backup yet: said without looking for the reader {warnings} {labels}")

    def export() -> dict:
        return json.load(open(os.path.join(sd, "anki", "export.json")))

    def decks_on_reader() -> set[str]:
        return {d["name"] for d in export()["decks"] if d["count"]}

    # 1. First sync: nothing on the reader; W is added.
    srv.socket.close()  # not listening yet: connections are refused until the reader "joins"
    srv.socket = __import__("socket").socket()
    srv.socket.setsockopt(__import__("socket").SOL_SOCKET, __import__("socket").SO_REUSEADDR, 1)
    srv.socket.bind(("127.0.0.1", srv.server_port))
    threading.Timer(2.4, srv.socket.listen).start()
    sync([did])
    check(not warnings, f"first sync: no warning {warnings}")
    check(shown[-1] == [], f"the window showed no decks on the reader ({shown[-1]})")
    check(infos and "On the X4 Pro: W" in infos[0], f"summary names the deck: {infos[:1]}")
    check(decks_on_reader() == {"W"} and export()["roots"] == [did] and export()["version"] == 5,
          f"the reader has W, root {export().get('roots')}")
    check(op_threads and MAIN not in op_threads, f"{len(op_threads)} steps ran off the main thread")
    check(slowest_main < 0.3, f"longest main-thread callback {slowest_main:.2f} s")
    steps = [line for lab in labels for line in lab.splitlines()]
    for want in ("✓ Connected to the X4 Pro", "✓ Got the X4 Pro's reviews", "✓ Converted 3 cards",
                 "Converting the cards", "Sending to the X4 Pro", "Getting the X4 Pro's reviews... (Esc cancels)"):
        check(any(s.startswith(want) for s in steps), f"progress shows '{want}'")
    check(any("miniAnki > Menu > Connect to computer > Join a Network" in s for s in steps)
          and not any("Anki > Menu" in s.replace("miniAnki > Menu", "") for s in steps),
          "the way to the reader's Wi-Fi is named as the reader shows it (miniAnki > Menu)")

    # 2. The reader studies two W cards; W is renamed in Anki and the add-on's
    # record of the export is lost. Sync with nothing checked keeps W on the reader.
    reader = Reader(sd, export()["export_id"])
    now = int(time.time() * 1000)
    for i, cid in enumerate(cids[:2]):
        reader.answer(cid, 3, now + i * 1000)
    reader.write()
    col.decks.rename(col.decks.get(did), "W renamed")
    shutil.rmtree(os.path.join(mw.addonManager.addonsFolder("x4proanki"), "user_files", "test", "states"))
    sync([])
    check(not warnings, f"sync: no warning {warnings}")
    check(shown[-1] == [did], f"the window listed W as on the reader ({shown[-1]})")
    check(infos and "Added 2 reviews from the X4 Pro" in infos[0], f"sync summary: {infos[:1]}")
    check(col.db.scalar("select count() from revlog") == 2, "two reviews in Anki")
    check("no record of the export" in infos[0], "summary says this computer had no record of the export")
    check(decks_on_reader() == {"W renamed"}, f"the renamed deck went back to the reader ({decks_on_reader()})")
    check("✓ Added 2 reviews to Anki" in "\n".join(labels), "progress lists the merge as done")
    check(col.decks.get(did)["newToday"][1] == 2, "the reader's two new cards count toward Anki's daily limit")

    # 3. Adding V keeps W: the reader holds both.
    sync([vid])
    check(not warnings and decks_on_reader() == {"W renamed", "V"}, f"V added, W kept ({decks_on_reader()} {warnings})")
    check(sorted(export()["roots"]) == sorted([did, vid]), f"roots {export()['roots']}")

    # 4. On the reader: a W answer, a V answer, then V deleted there (X line). The
    # V answer does not reach Anki, V leaves the reader, W stays.
    reader = Reader(sd, export()["export_id"])
    reader.seq = 100
    t = int(time.time() * 1000) + 5000
    reader.answer(cids[2], 3, t)
    reader.answer(vcids[0], 3, t + 1000)
    vindex = [d["name"] for d in export()["decks"]].index("V")
    vnote = col.get_card(vcids[1]).nid
    e, q = reader.export_id, reader.seq
    reader.write(f"F,{e},{q + 1},{vcids[0]},1,{t + 1500}\nD,{e},{q + 2},{vnote},{t + 1600}\n"
                 f"X,{e},{q + 3},{vindex},{t + 2000}\n")
    before = col.db.scalar("select count() from revlog")
    sync([])
    check(not warnings, f"sync after deleting V: no warning {warnings}")
    check(shown[-1] == [did], f"the window no longer lists V on the reader ({shown[-1]})")
    check(col.db.scalar("select count() from revlog") == before + 1, "only the W answer reached Anki")
    check(not col.db.scalar("select count() from revlog where cid = ?", vcids[0]), "the V answer did not")
    check(col.get_card(vcids[0]).user_flag() == 0, "nor the V flag")
    check(col.db.scalar("select 1 from notes where id = ?", vnote) == 1, "nor the V note deletion")
    check(decks_on_reader() == {"W renamed"} and export()["roots"] == [did], f"V left the reader ({decks_on_reader()})")
    names = os.listdir(os.path.join(sd, "anki"))
    check("reviews.log" not in names, "the log was retired on the reader")

    # 5. V can be put back.
    sync([vid])
    check(decks_on_reader() == {"W renamed", "V"}, f"V back on the reader ({decks_on_reader()})")

    # 6. A log with nothing but a deck deletion: V goes, and the log is kept on the computer.
    eid = export()["export_id"]
    vindex = [d["name"] for d in export()["decks"]].index("V")
    with open(os.path.join(sd, "anki", "reviews.log"), "w") as f:
        f.write(f"X,{eid},7,{vindex},{int(time.time() * 1000)}\n")
    sync([])
    check(not warnings and decks_on_reader() == {"W renamed"}, f"X-only log: V left ({decks_on_reader()} {warnings})")
    logs = os.path.join(mw.addonManager.addonsFolder("x4proanki"), "user_files", "test", "logs")
    check(not [n for n in os.listdir(os.path.join(sd, "anki")) if n.startswith("reviews")]
          and any(eid in n for n in os.listdir(logs)), "the X-only log left the reader and is kept on the computer")

    # 7. Device = X3 while the X4 Pro is on Wi-Fi: stops once the reader is found,
    # before anything is read or written.
    staging = os.path.join(mw.addonManager.addonsFolder("x4proanki"), "user_files", "test")
    files_before = {n: open(os.path.join(sd, "anki", n), "rb").read() for n in os.listdir(os.path.join(sd, "anki"))
                    if os.path.isfile(os.path.join(sd, "anki", n))}
    windows = len(shown)
    mw.config["device"] = "x3"
    sync([])
    want = ("The reader on Wi-Fi is an X4 Pro, but Device is set to X3. Nothing was changed. "
            "Choose X4 Pro and sync again.")
    check(warnings == [want], f"mismatch message: {warnings}")
    check(len(shown) == windows and not os.path.exists(os.path.join(staging, "wifi-sd-x3")),
          "nothing pulled, no deck window")
    check(files_before == {n: open(os.path.join(sd, "anki", n), "rb").read() for n in files_before},
          "the reader's files are unchanged")

    # 8. The same add-on with Device = X3 syncs an X3 (its own SD card): export for
    # the X3, its reviews merged; then the X4 Pro again with Device = X4 Pro.
    sd3 = os.path.join(tmp, "x3-sd")
    os.makedirs(sd3)
    FakeReader.sd, FakeReader.device = sd3, "X3"
    sync([vid])
    check(not warnings and "On the X3: V" in (infos or [""])[0], f"X3 first sync: {warnings} {infos[:1]}")
    x3_export = json.load(open(os.path.join(sd3, "anki", "export.json")))
    check(x3_export["device"] == "x3", f"X3 export says device x3 ({x3_export.get('device')})")
    check(os.path.isdir(os.path.join(staging, "wifi-sd-x3")), "the X3 has its own staging folder")
    reader = Reader(sd3, x3_export["export_id"])
    reader.answer(vcids[2], 3, int(time.time() * 1000) + 9000)
    reader.write()
    before = col.db.scalar("select count() from revlog")
    sync([])
    check(not warnings and "Added 1 reviews from the X3" in (infos or [""])[0], f"X3 merge: {warnings} {infos[:1]}")
    check(col.db.scalar("select count() from revlog where cid = ?", vcids[2]) == 1 and
          col.db.scalar("select count() from revlog") == before + 1, "the X3 answer reached Anki")
    FakeReader.sd, FakeReader.device = sd, "xteink_x4_pro"
    mw.config["device"] = "x4pro"
    reader = Reader(sd, export()["export_id"])
    reader.seq = 200
    reader.answer(cids[0], 3, int(time.time() * 1000) + 20000)
    reader.write()
    sync([])
    check(not warnings and "Added 1 reviews from the X4 Pro" in (infos or [""])[0],
          f"X4 Pro merge with the same add-on: {warnings} {infos[:1]}")
    check(export()["device"] == "x4pro", f"the X4 Pro export stays x4pro ({export().get('device')})")

    # 9. SD card folder: its export.json says another device than the setting: stops too.
    mw.config["device"] = "x4"
    addon._pick_target = lambda *a: sd3
    sync([])
    check(warnings == ["The SD card was written for an X3, but Device is set to X4. Nothing was changed. "
                       "Choose X3 and sync again."], f"SD card mismatch: {warnings}")
    addon._pick_target = lambda *a: "wifi"
    mw.config["device"] = "x4pro"

    def reader_files() -> dict:
        return {os.path.relpath(os.path.join(dp, f), sd): open(os.path.join(dp, f), "rb").read()
                for dp, _ds, fs in os.walk(sd) for f in fs}

    # 10. The reader runs an older firmware: stops before changing anything, says to update it.
    reader = Reader(sd, export()["export_id"])
    reader.seq = 300
    reader.answer(cids[1], 3, int(time.time() * 1000) + 30000)
    reader.write()
    before, revs = reader_files(), col.db.scalar("select count() from revlog")
    FakeReader.version = "2.1.0-minianki1.0.1-abc1234"
    sync([])
    check(len(warnings) == 1 and "firmware 1.0.1" in warnings[0] and "Update the reader's firmware" in warnings[0],
          f"older firmware: {warnings}")
    FakeReader.version = "2.1.0-rc"  # not the miniAnki firmware at all
    sync([])
    check(len(warnings) == 1 and "does not run the miniAnki firmware" in warnings[0], f"other firmware: {warnings}")
    check(reader_files() == before and col.db.scalar("select count() from revlog") == revs,
          "firmware mismatch: nothing changed on the reader or in Anki")
    FakeReader.version = test_merge.FIRMWARE

    # 11. The reader counts its last answer on another day than Anki (its time zone is
    # off): asks; "No" changes nothing, "Yes" merges (the reader cannot take its day back,
    # so after the time zone is set the same answers still look off).
    state_path = os.path.join(sd, "anki", "state.json")
    st = json.load(open(state_path))
    st["day"] += 1
    json.dump(st, open(state_path, "w"))
    before = reader_files()
    asked.clear()
    answers[:] = [False]
    sync([], quiet=True)
    check(any("time zone" in a and "Settings > System > Clock" in a and "Merge now?" in a for a in asked),
          f"time zone: asks {asked}")
    check(not warnings and reader_files() == before and col.db.scalar("select count() from revlog") == revs,
          f"time zone, No: nothing changed {warnings}")
    asked.clear()
    answers[:] = [True]
    sync([])
    check(any("time zone" in a for a in asked), f"asked again on the next sync: {asked}")
    check(not warnings and "Added 1 reviews" in (infos or [""])[0], f"Yes: merges {warnings} {infos[:1]}")
    check("today's study counts" in infos[0], f"and the reader's counts are set right: {infos[:1]}")

    # 12. The collection lost reviews that were merged (a backup restored): the add-on
    # asks. Closing the box (Esc) or Cancel stops the sync and changes nothing (asked again
    # next time); "Add again" adds them from its kept logs; "Don't add" goes on without
    # them and does not ask again.
    logs = os.path.join(staging, "logs")
    lost = col.db.scalar("select max(id) from revlog")
    col.db.execute("delete from revlog where id = ?", lost)
    for closed in ("Esc", "Cancel"):
        before = reader_files()
        asked.clear()
        box_answers[:] = [closed]
        sync([], quiet=True)
        check(any("no longer in Anki" in a and "1 reviews" in a for a in asked), f"asks about the lost review: {asked}")
        check(MessageBox.shown[-1] == ["Add again", "Don't add", "Cancel"], f"three choices: {MessageBox.shown[-1]}")
        check(not infos and not warnings and reader_files() == before
              and not col.db.scalar("select 1 from revlog where id = ?", lost)
              and not any(n.endswith(".declined.log") for n in os.listdir(logs)),
              f"{closed}: the sync stops, nothing is changed or declined {infos} {warnings}")
    asked.clear()
    box_answers[:] = ["Add again"]
    sync([])
    check(any("no longer in Anki" in a for a in asked), f"asked again after a cancel: {asked}")
    check(not warnings and col.db.scalar("select 1 from revlog where id = ?", lost) == 1
          and "added again from the add-on's logs: 1" in infos[0], f"the lost review is back: {warnings} {infos[:1]}")
    col.db.execute("delete from revlog where id = ?", lost)
    asked.clear()
    box_answers[:] = ["Don't add"]
    sync([])
    check(any("no longer in Anki" in a for a in asked) and not warnings and infos
          and not col.db.scalar("select 1 from revlog where id = ?", lost)
          and any(n.endswith(".declined.log") for n in os.listdir(logs)),
          f"Don't add: the sync goes on without the review {warnings} {infos[:1]}")
    asked.clear()
    sync([])
    check(not asked and not warnings, f"and it is not asked about again: {asked} {warnings}")
    backups = os.path.join(tmp, "addons", "backups", "miniAnki")
    check(os.path.isdir(backups) and all(n.endswith(".colpkg") for n in os.listdir(backups)) and os.listdir(backups),
          "collection backups are in the add-on's own folder of Anki's backups")

    # 13. Restore the reader from a backup: reviews still on the reader go to Anki first,
    # then the chosen backup's decks are on the reader, and the next sync updates them.
    from x4proanki import backup as backup_mod
    kept = backup_mod.reader_backups(staging)
    check(len(kept) >= 2 and all(b["device"] in ("x4pro", "x3") for b in kept), f"reader backups kept: {len(kept)}")
    reader = Reader(sd, export()["export_id"])
    reader.seq = 400
    reader.answer(cids[2], 3, int(time.time() * 1000) + 40000)
    reader.write()
    revs = col.db.scalar("select count() from revlog")
    picked: list[dict] = []
    addon._pick_backup = lambda bs: picked.append(bs[-1]) or bs[-1]  # the oldest of this reader's
    infos.clear()
    warnings.clear()
    addon.on_restore()
    run_main_loop()
    check(not warnings and infos and "backup" in infos[0], f"restore: {warnings} {infos[:1]}")
    check(col.db.scalar("select count() from revlog") == revs + 1, "the reader's answer reached Anki before the restore")
    check(picked and export()["export_id"] == picked[0]["export_id"], "the reader has the backup's export")
    check(not os.path.exists(os.path.join(sd, "anki", "reviews.log")), "the merged log left the reader")
    sync([])
    check(not warnings and "Exported again because" in infos[0] and export()["export_id"] != picked[0]["export_id"],
          f"the next sync brings the restored decks up to date: {warnings} {infos[:1]}")
    sync([])
    check(not warnings and "unchanged" in infos[0], f"then nothing is left to do: {warnings} {infos[:1]}")

    # 14. Putting a backup back over Wi-Fi dies part-way; Restore is chosen again with the
    # same backup: the files that got through are not sent again.
    FakeReader.uploads, FakeReader.die_after = [], 3
    restore()
    check(len(warnings) == 1 and "Putting the backup back stopped" in warnings[0]
          and not os.path.exists(os.path.join(sd, "anki", "export.json")), f"the reader left while it was sent: {warnings}")
    sent_first = set(FakeReader.uploads) - {"/anki/sending.json"}
    FakeReader.dead, FakeReader.uploads = False, []
    restore()
    check(not warnings and infos and export()["export_id"] == picked[-1]["export_id"],
          f"restored again: the reader has the backup {warnings} {infos[:1]}")
    check(sent_first and not sent_first & set(FakeReader.uploads),
          f"the files sent before are not sent again: {sorted(sent_first & set(FakeReader.uploads))}")

    # 15. Restore to an SD card folder never replaces a folder the add-on did not write,
    # nor the card of another reader model.
    own = os.path.join(tmp, "someone")
    os.makedirs(os.path.join(own, "anki"))
    open(os.path.join(own, "anki", "notes.txt"), "w").write("mine")
    addon._pick_target = lambda *a: own
    restore()
    check(len(warnings) == 1 and "did not write" in warnings[0] and os.listdir(os.path.join(own, "anki")) == ["notes.txt"],
          f"someone's own /anki folder is refused: {warnings}")
    addon._pick_target = lambda *a: sd3
    before3 = {n: open(os.path.join(sd3, "anki", n), "rb").read() for n in ("export.json", "state.json")}
    restore()
    check(len(warnings) == 1 and "written for an X3, but Device is set to X4 Pro" in warnings[0]
          and before3 == {n: open(os.path.join(sd3, "anki", n), "rb").read() for n in before3},
          f"an X3's card is refused for an X4 Pro's backup: {warnings}")
    addon._pick_target = lambda *a: "wifi"

    # 16. Esc while the cards are converted, and while they are sent: said, the reader
    # keeps its decks, and the next sync does the work.
    sync([])  # bring the restored decks up to date first
    note = col.get_card(cids[0]).note()
    note["Back"] = "edited before a cancel"
    col.update_note(note)
    for step in ("Converting the cards", "Sending to the"):
        before, eid = reader_files(), export()["export_id"]
        Progress.cancel_at = step
        sync([])
        Progress.cancel_at = None
        check(not warnings and infos and "(cancelled)" in infos[0] and "Sync again" in infos[0],
              f"Esc at '{step}': the summary says it was cancelled {warnings} {infos[:1]}")
        check(reader_files() == before and export()["export_id"] == eid, f"Esc at '{step}': the reader is as it was")
        check(any("(Esc cancels)" in lab for lab in labels), "the step says Esc cancels")
        check("No new reviews" in infos[0] and "reviews are in Anki" not in infos[0],
              f"nothing was merged: the summary does not say reviews are in Anki {infos[:1]}")
    reader = Reader(sd, export()["export_id"])
    reader.seq = 450
    reader.answer(cids[2], 3, int(time.time() * 1000) + 45000)
    reader.write()
    Progress.cancel_at = "Sending to the"
    sync([])
    Progress.cancel_at = None
    check(not warnings and "Added 1 reviews" in infos[0] and "The reviews are in Anki, but the X4 Pro was not updated "
          "(cancelled)" in infos[0] and "not counted twice" in infos[0],
          f"Esc after reviews were merged: the summary says they are in Anki {warnings} {infos[:1]}")
    Progress.cancel_at = "Getting the"
    before = reader_files()
    sync([])
    Progress.cancel_at = None
    check(warnings == ["Cancelled. Nothing was changed."] and reader_files() == before,
          f"Esc while the reader's reviews are read: cancelled {warnings}")
    sync([])
    check(not warnings and "Exported again because" in infos[0] and export()["export_id"] != eid,
          f"the next sync sends the edit: {warnings} {infos[:1]}")

    # 17. The reader leaves while a new export is sent (its export.json already removed);
    # the next sync finishes the transfer and says so.
    note["Back"] = "edited before the reader left"
    col.update_note(note)
    FakeReader.uploads, FakeReader.die_after = [], 3
    sync([])
    check(not warnings and infos and "was not updated" in infos[0] and "it goes on from the last file sent" in infos[0]
          and not os.path.exists(os.path.join(sd, "anki", "export.json")), f"the reader left: {warnings} {infos[:1]}")
    check(any("trying again" in lab for lab in labels), "the progress window said the request is tried again")
    FakeReader.dead = False
    sync([])
    check(not warnings and "the transfer that had stopped was finished (" in infos[0] and "unchanged" not in infos[0]
          and os.path.exists(os.path.join(sd, "anki", "export.json")), f"finished by the next sync: {warnings} {infos[:1]}")
    sync([])
    check(not warnings and "unchanged, nothing new" in infos[0], f"after that nothing is left: {infos[:1]}")

    # 18. keep_backups 0: no collection backup is made, and no message says one was.
    mw.config["keep_backups"] = 0
    made = sorted(os.listdir(backups))
    reader = Reader(sd, export()["export_id"])
    reader.seq = 500
    reader.answer(cids[1], 3, int(time.time() * 1000) + 50000)
    reader.write()
    sync([])
    check(not warnings and "Added 1 reviews from the X4 Pro." in infos[0] and "backup was made" not in infos[0]
          and sorted(os.listdir(backups)) == made, f"keep_backups 0: no backup, none claimed {warnings} {infos[:1]}")
    del mw.config["keep_backups"]

    # 19. An SD card folder left by a Wi-Fi send that did not finish (deck files, no
    # export.json). With reviews not in Anki yet it is refused, naming the Restore command;
    # without, the decks can be written anew there. Picking its /anki folder is the same card.
    card = os.path.join(tmp, "card")
    shutil.copytree(sd, card)
    reader = Reader(card, export()["export_id"])
    reader.seq = 600
    reader.answer(cids[2], 3, int(time.time() * 1000) + 60000)
    reader.write()
    os.remove(os.path.join(card, "anki", "export.json"))
    open(os.path.join(card, "anki", "sending.json"), "w").write('{"export_id": "0123456789abcdef"}')
    check(addon._sd_root(os.path.join(card, "anki")) == card, "the /anki folder of an unfinished send is known as the card's")
    os.makedirs(os.path.join(tmp, "marker", "anki"))
    open(os.path.join(tmp, "marker", "anki", "sending.json"), "w").write("{}")
    check(addon._sd_root(os.path.join(tmp, "marker", "anki")) == os.path.join(tmp, "marker"),
          "also with nothing but the marker of a send")
    os.makedirs(os.path.join(own, "sub", "anki"))
    check(addon._sd_root(os.path.join(own, "sub", "anki")) == os.path.join(own, "sub", "anki"),
          "an empty folder named anki is not taken for a card's")
    addon._pick_target = lambda *a: addon._sd_root(os.path.join(card, "anki"))
    revs, before = col.db.scalar("select count() from revlog"), sorted(os.listdir(os.path.join(card, "anki")))
    asked.clear()
    sync([])
    check(len(warnings) == 1 and "no anki/export.json" in warnings[0] and "1 reviews that are not in Anki" in warnings[0]
          and "Restore the reader from a backup" in warnings[0] and not asked
          and sorted(os.listdir(os.path.join(card, "anki"))) == before
          and col.db.scalar("select count() from revlog") == revs, f"unfinished send with reviews: refused {warnings}")
    os.remove(os.path.join(card, "anki", "reviews.log"))
    asked.clear()
    answers[:] = [False]
    sync([], quiet=True)
    check(any("Write them anew?" in a for a in asked) and not warnings and not infos
          and sorted(os.listdir(os.path.join(card, "anki"))) == sorted(set(before) - {"reviews.log"}),
          f"asked whether to write the decks anew; No changes nothing: {asked} {warnings}")
    answers[:] = [True]
    sync([did])
    written = json.load(open(os.path.join(card, "anki", "export.json")))
    check(not warnings and infos and "written to the SD card" in infos[0]
          and [d["name"] for d in written["decks"]] == ["W renamed"]
          and sorted(os.listdir(os.path.join(card, "anki"))) == ["decks", "export.json", "state.json"],
          f"Yes: the decks are written anew {warnings} {infos[:1]}")
    addon._pick_target = lambda *a: "wifi"

    # 20. Restore to an SD card folder checks the firmware the reader left on the card, as
    # a sync does (its firmware.txt, else the mark in its state.json).
    open(os.path.join(card, "anki", "firmware.txt"), "w").write("2.1.0-minianki1.0.1-abc")
    addon._pick_target = lambda *a: card
    before = sorted(os.listdir(os.path.join(card, "anki")))
    shown_backups = len(picked)
    restore()
    check(len(warnings) == 1 and "firmware 1.0.1" in warnings[0] and len(picked) == shown_backups
          and sorted(os.listdir(os.path.join(card, "anki"))) == before, f"SD restore onto an older firmware's card: stops {warnings}")
    open(os.path.join(card, "anki", "firmware.txt"), "w").write(test_merge.FIRMWARE)
    restore()
    check(not warnings and infos and "written to the SD card" in infos[0], f"with this firmware it goes on: {warnings} {infos[:1]}")

    # 21. keep_reader_backups 0: the Restore texts do not say that backups are made.
    said: list[str] = []
    addon._pick_target = lambda title, what: said.append(what) or "wifi"
    mw.config.update(keep_reader_backups=0, device="x4")  # no backup of an X4 was ever made
    restore()
    check("keep_reader_backups is 0" in said[-1] and "keeps one" not in said[-1], f"the Restore box says none are made: {said[-1]}")
    check(len(warnings) == 1 and "keep_reader_backups is 0" in warnings[0] and "makes one" not in warnings[0],
          f"and so does the 'no backup' message: {warnings}")
    del mw.config["keep_reader_backups"]
    restore()
    check("keeps one from before each sync" in said[-1] and "makes one before each sync" in warnings[0],
          "by default they say a backup is made before each sync")
    mw.config["device"] = "x4pro"
    addon._pick_target = lambda *a: "wifi"

    # 21b. The reader logged an answer and lost power before it wrote the card; the sync
    # comes before the reader repaired its file: the deck is sent again from Anki.
    sync([])
    reader = Reader(sd, export()["export_id"])
    reader.seq = 650
    reader.save_cards = False
    reader.answer(cids[1], 3, int(time.time() * 1000) + 65000)
    reader.write()
    eid = export()["export_id"]
    sync([])
    check(not warnings and "Added 1 reviews" in infos[0] and "did not save its last change" in infos[0]
          and export()["export_id"] != eid, f"a card file behind the reader's log: its deck is sent again {warnings} {infos[:1]}")
    sent_card = test_merge.reader_cards(sd)[cids[1]]
    check(sent_card.reps == col.get_card(cids[1]).reps,
          f"and the reader's card is Anki's again ({sent_card.reps}, {col.get_card(cids[1]).reps})")

    # 22. A reader left by another computer's Wi-Fi send that did not finish (its marker, deck
    # files, no export.json), synced over Wi-Fi here: said and asked, as for an SD card folder.
    sync([])
    eid = export()["export_id"]
    os.remove(os.path.join(sd, "anki", "export.json"))
    open(os.path.join(sd, "anki", "sending.json"), "w").write('{"export_id": "0123456789abcdef"}')
    before, windows = reader_files(), len(shown)
    asked.clear()
    answers[:] = [False]
    sync([], quiet=True)
    check(any("did not finish" in a and "Write them anew?" in a for a in asked) and not warnings and not infos
          and len(shown) == windows and reader_files() == before,
          f"another computer's unfinished send over Wi-Fi: asked before anything is written {asked} {warnings}")
    answers[:] = [True]
    sync([did])
    check(not warnings and infos and export()["export_id"] != eid
          and "sending.json" not in os.listdir(os.path.join(sd, "anki")), f"Yes: the decks are sent anew {warnings} {infos[:1]}")

    # 23. A reader with another collection's decks whose day is not this collection's: the
    # question is about the other collection, not about the reader's clock.
    reader = Reader(sd, export()["export_id"])
    reader.seq = 700
    reader.answer(cids[0], 3, int(time.time() * 1000) + 70000)
    reader.write()
    state_path = os.path.join(sd, "anki", "state.json")
    st = json.load(open(state_path))
    json.dump({**st, "day": st["day"] + 10}, open(state_path, "w"))
    ex = export()
    json.dump({**ex, "collection": "another-collection"}, open(os.path.join(sd, "anki", "export.json"), "w"))
    asked.clear()
    answers[:] = [False]
    sync([], quiet=True)
    check(len(asked) == 1 and "another Anki collection" in asked[0] and "time zone" not in asked[0] and not warnings,
          f"another collection's reader: asked about the collection only {asked} {warnings}")
    srv.shutdown()
    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    # Leave without Python's teardown: the stand-in Qt objects made on worker threads
    # crash it (exit 139) after the result is printed.
    os._exit(code)
