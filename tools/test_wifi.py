"""Wi-Fi sync against a stand-in for the reader's web server (same routes and rules
as firmware/src/network/CrossPointWebServer.cpp): the first export, a merge that
leaves the decks, only the changed deck sent, a send that dies (before and after the
reader's export.json is removed) and is taken up again, requests tried again after a
dropped connection, and readers whose files came from elsewhere. Files go over the
reader's WebSocket upload (one connection for all of them), by HTTP when it is not there.

    python tools/test_wifi.py      (Anki oracle venv, like test_merge.py)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import socketserver
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge import FIRMWARE, Reader  # noqa: E402
from x4proanki import fmt, readerdecks, wifi  # noqa: E402
from x4proanki.exporter import PendingReviewsError, compare, export_decks, export_needed, finish_sync  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402

ok = True


def check(cond, msg):
    global ok
    if not cond:
        ok = False
        print("FAIL:", msg)


class FakeReader(BaseHTTPRequestHandler):
    sd = ""
    device = "xteink_x4_pro"  # /api/status "device" (X3/X4 readers say "X3"/"X4")
    version = FIRMWARE  # /api/status "version"
    clock_off = 0  # /api/status "time" is this many seconds off the real time
    uploads: list[str] = []
    requests = 0
    posts = 0
    fail_upload: str | None = None  # answers this upload with an error, once
    die_after: int | None = None  # after this many more uploads the reader leaves File Transfer
    dead = False  # File Transfer is closed: every connection is dropped
    drop_once: set[str] = set()  # upload names whose first try gets a dropped connection

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")  # as the reader's server: one request per connection
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _drop(self):
        """Closes the connection without an answer (the reader went away)."""
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.close_connection = True

    def _q(self):
        u = urllib.parse.urlparse(self.path)
        return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

    def _local(self, p):
        return os.path.join(self.sd, p.lstrip("/"))

    def do_GET(self):
        FakeReader.requests += 1
        if FakeReader.dead:
            return self._drop()
        path, q = self._q()
        if path == "/api/status":
            st = {"device": self.device, "version": self.version, "time": int(time.time()) + self.clock_off}
            return self._send(200, json.dumps(st).encode(), "application/json")
        if path == "/api/files":
            d = self._local(q["path"])
            if not os.path.isdir(d):  # the reader answers an empty list for a missing folder
                return self._send(200, b"[]", "application/json")
            items = [{"name": n, "size": os.path.getsize(os.path.join(d, n)),
                      "isDirectory": os.path.isdir(os.path.join(d, n))} for n in os.listdir(d)]
            return self._send(200, json.dumps(items).encode(), "application/json")
        if path == "/download":
            name = q["path"].rsplit("/", 1)[1]
            if name.startswith("."):
                return self._send(403, b"Cannot access system files")
            p = self._local(q["path"])
            if not os.path.isfile(p):
                return self._send(404, b"Not found")
            return self._send(200, open(p, "rb").read(), "application/octet-stream")
        self._send(404)

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def _file_part(self, body):
        b = self.headers["Content-Type"].split("boundary=")[1].encode()
        part = body.split(b"--" + b)[1]
        head, data = part.split(b"\r\n\r\n", 1)
        name = head.split(b'filename="')[1].split(b'"')[0].decode()
        return name, data[:-2]

    def _uploading(self, name: str) -> bool:
        """False when this upload does not get through (the connection is dropped)."""
        if name in FakeReader.drop_once:
            FakeReader.drop_once.discard(name)
            self._drop()
            return False
        if FakeReader.die_after is not None:
            if FakeReader.die_after == 0:
                FakeReader.die_after, FakeReader.dead = None, True
                self._drop()
                return False
            FakeReader.die_after -= 1
        return True

    def do_POST(self):
        FakeReader.requests += 1
        FakeReader.posts += 1
        path, q = self._q()
        body = self._body()
        if FakeReader.dead:
            return self._drop()
        form = {k: v[0] for k, v in urllib.parse.parse_qs(body.decode("latin-1")).items()} \
            if "urlencoded" in self.headers.get("Content-Type", "") else {}
        if path == "/mkdir":
            if form["name"].startswith("."):
                return self._send(400, b"Cannot create protected folder")
            d = os.path.join(self._local(form["path"]), form["name"])
            if os.path.exists(d):
                return self._send(400, b"Folder already exists")
            os.mkdir(d)
            return self._send(200, b"Folder created")
        if path == "/delete":
            failed = ""
            for p in json.loads(form["paths"]):
                lp = self._local(p)
                if not os.path.exists(lp):
                    failed += f"{p} (not found); "
                elif os.path.isdir(lp) and os.listdir(lp):
                    failed += f"{p} (folder not empty); "
                elif os.path.isdir(lp):
                    os.rmdir(lp)
                else:
                    os.remove(lp)
            if failed:
                return self._send(500, b"Failed to delete some items: " + failed.encode())
            return self._send(200, b"All items deleted successfully")
        if path == "/upload":
            name, data = self._file_part(body)
            if name == FakeReader.fail_upload:  # the reader refuses this file
                FakeReader.fail_upload = None
                return self._send(500, b"Transfer interrupted")
            if not self._uploading(name):
                return
            d = self._local(q.get("path", "/"))
            if not os.path.isdir(d):
                return self._send(400, b"Failed to create file on SD card")
            p = os.path.join(d, name)
            if os.path.exists(p) and q.get("overwrite") != "1":
                return self._send(400, b"File already exists: " + name.encode())
            open(p, "wb").write(data)
            self.uploads.append(q.get("path", "/").rstrip("/") + "/" + name)
            return self._send(200, b"File uploaded successfully")
        if path == "/api/fonts/upload":
            name, data = self._file_part(body)
            if not self._uploading(name):
                return
            d = os.path.join(self.sd, ".fonts", q["family"])
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, name), "wb").write(data)
            self.uploads.append(f"/.fonts/{q['family']}/{name}")
            return self._send(200, b'{"ok":true}', "application/json")
        if path == "/api/fonts/delete":
            shutil.rmtree(os.path.join(self.sd, ".fonts", json.loads(body)["family"]), ignore_errors=True)
            return self._send(200, b"{}")
        self._send(404)


class FakeWs(socketserver.StreamRequestHandler):
    """The reader's WebSocket upload (CrossPointWebServer.cpp onWebSocketEvent, port 81):
    "START:<name>:<size>:<folder>" -> "READY" -> binary frames -> "DONE"; it does not
    replace a file. Shares the stand-in reader's SD folder and its ways to fail."""
    connections = 0
    makes_folders = True  # as the 1.1.0 firmware (never one with a protected name); False: the folder must exist

    def _frame(self):
        head = self.rfile.read(2)
        if len(head) < 2:
            return None, b""
        n = head[1] & 0x7F
        if n == 126:
            n = int.from_bytes(self.rfile.read(2), "big")
        elif n == 127:
            n = int.from_bytes(self.rfile.read(8), "big")
        key = self.rfile.read(4)
        data = self.rfile.read(n)
        return head[0] & 0x0F, bytes(b ^ key[i % 4] for i, b in enumerate(data))

    def _say(self, text: str) -> None:
        data = text.encode()
        self.wfile.write(bytes([0x81, len(data)]) + data)

    def handle(self):
        if FakeReader.dead:
            return
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.rfile.read(1)
        key = [ln.split(b": ")[1] for ln in head.split(b"\r\n") if ln.lower().startswith(b"sec-websocket-key")][0]
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        FakeWs.connections += 1
        out, want, got = None, 0, 0
        while True:
            op, data = self._frame()
            if op is None or op == 0x8 or FakeReader.dead:
                break
            if op == 0x1:
                _start, name, size, folder = data.decode().split(":", 3)
                d = os.path.join(FakeReader.sd, folder.lstrip("/"))
                if FakeWs.makes_folders and not any(part.startswith(".") for part in folder.split("/")):
                    os.makedirs(d, exist_ok=True)
                path = os.path.join(d, name)
                if os.path.exists(path):
                    self._say("ERROR:File already exists: " + name)
                elif not os.path.isdir(d):
                    self._say("ERROR:Failed to create file")
                elif name in FakeReader.drop_once:
                    FakeReader.drop_once.discard(name)
                    break  # the connection is lost
                elif FakeReader.die_after == 0:
                    FakeReader.die_after, FakeReader.dead = None, True
                    break
                else:
                    if FakeReader.die_after is not None:
                        FakeReader.die_after -= 1
                    out, want, got = path, int(size), 0
                    open(path, "wb").close()
                    self._say("READY")
            elif op == 0x2 and out:
                with open(out, "ab") as f:
                    f.write(data)
                got += len(data)
                if got >= want:
                    FakeReader.uploads.append("/" + os.path.relpath(out, FakeReader.sd))
                    out = None
                    self._say("DONE")
        if out and os.path.exists(out):
            os.remove(out)  # as abortWsUpload: an upload cut short leaves no file


def tree(root, under=""):
    """The files under `root`, but the reader's own note of its firmware (anki/firmware.txt),
    which no export holds and which stays on the reader."""
    out = {}
    for dp, _ds, fs in os.walk(os.path.join(root, under)):
        for f in fs:
            p = os.path.join(dp, f)
            if os.path.relpath(p, root) != os.path.join("anki", "firmware.txt"):
                out[os.path.relpath(p, root)] = open(p, "rb").read()
    return out


def loadable(sd: str) -> tuple[str | None, dict, dict]:
    """What the reader would load: its export id (None: it says "Transfer not finished"
    or has no decks), its font files and its deck files."""
    try:
        eid = json.load(open(os.path.join(sd, "anki", "export.json")))["export_id"]
    except OSError:
        eid = None
    return eid, tree(sd, ".fonts"), {k: v for k, v in tree(sd, os.path.join("anki", "decks")).items()
                                     if k.endswith(".bin")}


def main() -> int:
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    m = col.models.by_name("Basic")
    did, vid = col.decks.id("W"), col.decks.id("V")
    png = os.path.join(col.media.dir(), "dot.png")
    from PyQt6.QtGui import QImage
    from x4proanki import fontgen
    fontgen.ensure_app()
    img = QImage(40, 20, QImage.Format.Format_RGB32)
    img.fill(0x808080)
    img.save(png, "PNG")
    for d in (did, vid):
        for i in range(4):
            n = col.new_note(m)
            n["Front"], n["Back"] = f"q{d % 7}{i}", f"a{i} <img src=dot.png>" if i == 0 else f"a{i}"
            col.add_note(n, d)
    cids = sorted(col.find_cards('"deck:W"'))
    vcids = sorted(col.find_cards('"deck:V"'))
    time.sleep(1.1)  # notes added in an earlier second than the export
    roots = [did, vid]

    sd = os.path.join(tmp, "reader-sd")
    os.makedirs(os.path.join(sd, "books"))
    open(os.path.join(sd, "books", "keep.epub"), "w").write("x")
    FakeReader.sd = sd
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeReader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    ws = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeWs)
    ws.daemon_threads = True
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    ws_port = ws.server_address[1]
    dev = wifi.Device(f"127.0.0.1:{srv.server_port}", wait=0.05, ws_port=ws_port)
    state, staging = os.path.join(tmp, "state"), os.path.join(tmp, "staging")
    check(dev.status().get("version") == FIRMWARE, "the reader reports its firmware version")

    def sync(expect_reasons=None):
        """pull, merge, compare, export what changed, push: as the add-on's Sync."""
        wifi.pull(dev, staging)
        res = merge_log(col, staging, state)
        ch = compare(col, staging, state, roots, [])
        if expect_reasons is not None:
            check(bool(ch.reasons) == expect_reasons, f"reasons to export: {ch.reasons}")
        FakeReader.uploads = []
        if ch:
            exp = export_decks(col, roots, staging, state, changes=ch)
        else:
            exp = None
            finish_sync(staging)
        sent = wifi.push(dev, staging)
        return res, ch, exp, sent

    # 1. First export over Wi-Fi gives the reader the same files as a card-reader export.
    wifi.pull(dev, staging)
    export_decks(col, roots, staging, state)
    sent = wifi.push(dev, staging)
    direct = os.path.join(tmp, "direct")
    export_decks(col, roots, direct, os.path.join(tmp, "state2"))
    got, exp = tree(sd), tree(direct)
    check(set(got) - {os.path.join("books", "keep.epub")} == set(exp), f"same files: {sorted(set(got) ^ set(exp))}")
    for k in exp:
        if k.endswith(("cards.bin", "text.bin", ".png", ".pxc")):
            check(got.get(k) == open(os.path.join(staging, k), "rb").read(), f"{k} sent intact")
    check(any(k.startswith(".fonts/") for k in got), "font sent")
    check(os.path.exists(os.path.join(sd, "books", "keep.epub")), "other files on the reader untouched")
    check(FakeReader.uploads[-1] == "/anki/export.json", f"export.json is sent last: {FakeReader.uploads[-3:]}")
    check(FakeWs.connections == 1 and FakeReader.posts == sum(u.startswith("/.fonts/") for u in FakeReader.uploads) + 3,
          f"the files went over one WebSocket connection; HTTP only for the font and three removals (old font, export.json, the marker) "
          f"({FakeWs.connections} connections, {FakeReader.posts} HTTP posts)")
    check(not os.path.exists(os.path.join(sd, "anki", "sending.json")), "the sending marker is gone when it ends")
    print("export 1:", sent, "files sent")

    # 2. The reader studies; it writes its own state. Export over unmerged reviews is refused.
    reader = Reader(sd)
    now = int(time.time() * 1000)
    for i, cid in enumerate(cids[:2]):
        reader.answer(cid, 3, now + i * 1000)
    reader.write()
    wifi.pull(dev, staging)
    try:
        export_decks(col, roots, staging, state)
        check(False, "export over unmerged reviews was not refused")
    except PendingReviewsError:
        pass

    # 3. Merge over Wi-Fi: Anki has nothing new, the decks stay; only the log leaves the reader.
    w_cards = os.path.join(sd, "anki", "decks", str(did), "cards.bin")
    open(w_cards, "r+b").write(b"\x01")  # the reader rewrote an answered card's record
    res, ch, _exp, sent = sync(expect_reasons=False)
    check(res.reviews == 2 and res.applied == 2, f"two reviews merged ({res})")
    names = os.listdir(os.path.join(sd, "anki"))
    check("reviews.log" not in names, "reviews.log removed from the reader")
    check(not any(n.startswith("reviews.") for n in names), f"no merged log left on the reader: {names}")
    check(len(os.listdir(os.path.join(state, "logs"))) == 1, "the merged log is kept on the computer")
    check("state.json" in names and json.load(open(os.path.join(sd, "anki", "state.json")))["decks"][1]["new"] == 2,
          "the reader's state.json stays as the reader wrote it")
    check(sent == 0 and FakeReader.uploads == [], f"nothing is sent: {FakeReader.uploads}")
    check(open(w_cards, "rb").read(1) == b"\x01", "the reader's own cards.bin is not overwritten")
    check(col.db.scalar("select count() from revlog") == 2, "two reviews in Anki")
    res, ch, _exp, sent = sync(expect_reasons=False)
    check(res.reviews == 0 and sent == 0, "a second sync changes nothing")

    # 4. A note of V edited in Anki: only V's folder is made and sent again; W's stays
    # as the reader has it. The image is not sent again.
    note = col.get_card(vcids[1]).note()
    note["Back"] = "edited"
    col.update_note(note)
    res, ch, exp, sent = sync(expect_reasons=True)
    v = f"/anki/decks/{vid}"
    check(ch.decks == {vid} and exp.remade == [vid] and exp.converted == 4, f"only V is made again: {ch.decks}")
    check(sorted(FakeReader.uploads) == sorted([f"{v}/cards.bin", f"{v}/text.bin", "/anki/state.json",
                                                "/anki/sending.json", "/Anki.x3anki", "/anki/export.json"]),
          f"only V's cards and the small files are sent: {FakeReader.uploads}")
    check(open(w_cards, "rb").read(1) == b"\x01", "W's cards on the reader are untouched")
    check(tree(sd, "anki").keys() == tree(staging, "anki").keys(), "the reader has the export's files, no others")
    check(json.load(open(os.path.join(sd, "anki", "export.json")))["export_id"] == exp.export_id,
          "reader has the new export")
    check(export_needed(col, staging, state, roots, []) == [], "after it: nothing to send")

    # 4b. This computer lost its list of sent files: its copies of the decks are not taken
    # for the reader's (W's cards there are newer than the copy here), so nothing is sent
    # over them; a later change makes the decks again from Anki.
    os.remove(os.path.join(staging, wifi.MANIFEST))
    res, ch, exp, sent = sync(expect_reasons=False)
    check(sent == 0 and FakeReader.uploads == [] and open(w_cards, "rb").read(1) == b"\x01",
          f"lost list of sent files: the reader's cards are not overwritten ({FakeReader.uploads})")
    note = col.get_card(vcids[1]).note()
    note["Back"] = "edited after the list was lost"
    col.update_note(note)
    res, ch, exp, sent = sync(expect_reasons=True)
    check(loadable(sd)[0] == exp.export_id and tree(sd, "anki") == tree(staging, "anki")
          and export_needed(col, staging, state, roots, []) == [], "and the next export is whole again")

    # 5. A send that dies while the images go (before the reader's export.json is
    # removed): the reader keeps its whole old export, font included; the next sync
    # sends only what is missing.
    img.fill(0x202020)
    img.save(os.path.join(col.media.dir(), "more.png"), "PNG")
    for i in range(3):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"日本語{i}", f"かな{i} <img src=more.png>" if i == 0 else "x"  # new characters: a new font
        col.add_note(n, did)
    before = loadable(sd)
    wifi.pull(dev, staging)
    merge_log(col, staging, state)
    ch = compare(col, staging, state, roots, [])
    exp = export_decks(col, roots, staging, state, changes=ch)
    FakeReader.uploads, FakeReader.die_after = [], 1
    try:
        wifi.push(dev, staging)
        check(False, "a dead reader reported no error")
    except wifi.WifiError as e:
        check("File Transfer" in str(e), f"dead reader: {e}")
    check(len(FakeReader.uploads) == 1 and FakeReader.uploads[0].endswith((".png", ".pxc")),
          f"it died after one image: {FakeReader.uploads}")
    check(loadable(sd) == before, "died among the images: the old export is whole (cards, font)")
    FakeReader.dead = False
    reader = Reader(sd)  # the reader went on studying its old decks meanwhile
    reader.answer(cids[2], 3, int(time.time() * 1000) + 3000)
    reader.write()
    res, ch, exp, sent = sync(expect_reasons=True)
    check(res.reviews == 1, f"the answer given after the failed send is merged ({res})")
    check(sum(u.endswith((".png", ".pxc")) for u in FakeReader.uploads) == 1,
          f"the image sent before is not sent again: {FakeReader.uploads}")
    check(loadable(sd)[0] == exp.export_id and tree(sd, ".fonts") == tree(staging, ".fonts")
          and tree(sd, "anki") == tree(staging, "anki"), "the reader has the whole new export")

    # 6. A send that dies after the reader's export.json was removed (the font and the
    # cards are being replaced): the reader loads nothing ("Transfer not finished"),
    # never old decks with the new font; the next sync sends the rest.
    for i in range(2):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"한국어{i}", "더"
        col.add_note(n, vid)
    wifi.pull(dev, staging)
    merge_log(col, staging, state)
    ch = compare(col, staging, state, roots, [])
    exp = export_decks(col, roots, staging, state, changes=ch)
    fonts_sent: set[str] = set()
    for die_after in (3, 2):  # dies in the font, then again further on
        FakeReader.uploads, FakeReader.die_after = [], die_after
        try:
            wifi.push(dev, staging)
            check(False, "a dead reader reported no error")
        except wifi.WifiError:
            pass
        now_sent = {u for u in FakeReader.uploads if u.startswith("/.fonts/")}
        check(not fonts_sent & now_sent, f"font files sent before are not sent again: {sorted(fonts_sent & now_sent)}")
        fonts_sent |= now_sent
        eid, _font, _decks = loadable(sd)
        check(eid is None, f"died while replacing: no export.json on the reader ({eid})")
        check(os.path.exists(os.path.join(sd, "anki", "sending.json")), "the reader says which export is on its way")
        FakeReader.dead = False
        wifi.pull(dev, staging)
        check(json.load(open(os.path.join(staging, "anki", "export.json")))["export_id"] == exp.export_id,
              "unfinished send: this export is kept")
    FakeReader.uploads = []
    sent = wifi.push(dev, staging)
    check(FakeReader.uploads[-1] == "/anki/export.json" and 0 < sent < 9 + 6,
          f"only the rest is sent, export.json last: {FakeReader.uploads}")
    check(fonts_sent and not fonts_sent & set(FakeReader.uploads),
          f"the font files sent before the reader died are not among them: {sorted(fonts_sent & set(FakeReader.uploads))}")
    check(loadable(sd)[0] == exp.export_id and tree(sd, ".fonts") == tree(staging, ".fonts")
          and tree(sd, "anki") == tree(staging, "anki"), "the reader has the whole new export after all")
    check(export_needed(col, staging, state, roots, []) == [], f"and it is up to date: {export_needed(col, staging, state, roots, [])}")

    # 7. A dropped connection is tried again (bounded): the sync goes through.
    note = col.get_card(vcids[2]).note()
    note["Back"] = "edited again"
    col.update_note(note)
    FakeReader.drop_once = {"cards.bin", "export.json"}
    res, ch, exp, sent = sync(expect_reasons=True)
    check(not FakeReader.drop_once and loadable(sd)[0] == exp.export_id, "dropped requests were sent again")
    FakeReader.dead = True
    t = time.time()
    try:
        wifi.Device(f"127.0.0.1:{srv.server_port}", wait=0.05).status()
        check(False, "no error from a reader that never answers")
    except wifi.WifiError:
        check(time.time() - t < 5, "the tries are bounded")
    FakeReader.dead = False

    # 7a. While a request is tried again the progress line says so. Cancel is honoured
    # between files and before another try; what was sent stays sent, and the next push
    # sends the rest. A cancelled conversion leaves the export that was there.
    note = col.get_card(vcids[2]).note()
    note["Back"] = "edited for the cancel"
    col.update_note(note)
    n = col.new_note(m)
    n["Front"], n["Back"] = "w more", "x"
    col.add_note(n, did)
    wifi.pull(dev, staging)
    merge_log(col, staging, state)
    ch = compare(col, staging, state, roots, [])
    before = tree(staging)
    try:
        export_decks(col, roots, staging, state, changes=ch, cancelled=lambda: True)
        check(False, "a cancelled conversion went on")
    except fmt.Cancelled:
        check(tree(staging) == before, f"cancelled while converting: the export there stays, nothing half-made "
              f"{sorted(set(tree(staging)) ^ set(before))}")
    exp = export_decks(col, roots, staging, state, changes=ch)
    FakeReader.uploads, said = [], []
    try:
        wifi.push(dev, staging, progress=said.append, cancelled=lambda: len(FakeReader.uploads) >= 2)
        check(False, "a cancelled send went on")
    except fmt.Cancelled:
        check(len(FakeReader.uploads) == 2, f"cancelled between files: {FakeReader.uploads}")
    FakeReader.dead, asked = True, []
    t = time.time()
    try:  # the reader is gone: the first file's request fails, and cancel stops the tries
        wifi.push(dev, staging, progress=said.append, cancelled=lambda: asked.append(1) or len(asked) > 1)
        check(False, "a cancelled send to a vanished reader went on")
    except fmt.Cancelled:
        check(time.time() - t < 2, "cancelled while the reader does not answer: no more tries")
    # Esc while the add-on waits before another try: it stops then, without one more request.
    slow = wifi.Device(f"127.0.0.1:{srv.server_port}", wait=3, ws_port=ws_port)
    requests, t = FakeReader.requests, time.time()
    try:
        wifi.pull(slow, staging, cancelled=lambda: time.time() - t > 0.5)
        check(False, "a cancelled read from a vanished reader went on")
    except fmt.Cancelled:
        check(time.time() - t < 1.5 and FakeReader.requests == requests + 1,
              f"cancelled during the wait: stopped at once ({time.time() - t:.1f} s, {FakeReader.requests - requests} requests)")
    FakeReader.dead = False
    FakeReader.drop_once = {"text.bin"}
    first, FakeReader.uploads = set(FakeReader.uploads) - {"/anki/sending.json"}, []
    wifi.pull(dev, staging)
    sent = wifi.push(dev, staging, progress=said.append)
    check(any("trying again (1 of 3)" in t for t in said), f"a request tried again is said: {said[-6:]}")
    check(sent and first and not first & set(FakeReader.uploads) and loadable(sd)[0] == exp.export_id
          and tree(sd, "anki") == tree(staging, "anki"), f"the next push sends the rest: {FakeReader.uploads}")
    check(not any("/." in u and not u.startswith("/.fonts/") for u in FakeReader.uploads),
          "no file goes to a hidden folder by WebSocket (the reader would not make one)")

    # 7b. A reader whose WebSocket port does not answer: every file goes by HTTP upload.
    # And one that does not make folders by itself: the add-on makes them (HTTP mkdir).
    sub = col.decks.id("W::Sub")
    n = col.new_note(m)
    n["Front"], n["Back"] = "sub", "deck"
    col.add_note(n, sub)
    FakeWs.makes_folders = False
    res, ch, exp, sent = sync(expect_reasons=True)
    check(os.path.isfile(os.path.join(sd, "anki", "decks", str(sub), "cards.bin")) and loadable(sd)[0] == exp.export_id,
          "a reader that does not make the folder: the add-on makes it")
    FakeWs.makes_folders = True
    note = col.get_card(vcids[3]).note()
    note["Back"] = "by http"
    col.update_note(note)
    dev, fast = wifi.Device(f"127.0.0.1:{srv.server_port}", wait=0.05, ws_port=1), dev
    before = FakeWs.connections
    res, ch, exp, sent = sync(expect_reasons=True)
    check(FakeWs.connections == before and loadable(sd)[0] == exp.export_id and tree(sd, "anki") == tree(staging, "anki"),
          "without the WebSocket port the files go by HTTP")
    dev = fast

    # 8. Exported to the reader's SD card from this computer (new characters, so a new
    # font), then a Wi-Fi sync with nothing new in Anki: the reader's export is kept, and
    # the staging folder's files from the earlier Wi-Fi export must not replace it.
    n = col.new_note(col.models.by_name("Basic"))
    n["Front"], n["Back"] = "中文", "字"
    col.add_note(n, did)
    export_decks(col, roots, sd, state)  # written straight onto the reader's card
    before = (loadable(sd), open(os.path.join(sd, "Anki.x3anki"), "rb").read())
    res, ch, exp, sent = sync(expect_reasons=False)
    check(sent == 0 and FakeReader.uploads == [], f"SD-card export kept over Wi-Fi: nothing sent ({FakeReader.uploads})")
    check((loadable(sd), open(os.path.join(sd, "Anki.x3anki"), "rb").read()) == before,
          "the reader's decks, font and launcher stay those of its export")
    # The same again, but reading from the reader stops (Esc, or the Wi-Fi drops) after this
    # computer's copy of the old export was dropped: the next sync must not take the list
    # of the files it sent before for the reader's, and delete them there.
    n = col.new_note(col.models.by_name("Basic"))
    n["Front"], n["Back"] = "one more", "x"
    col.add_note(n, did)
    export_decks(col, roots, sd, state)
    before, asked = loadable(sd), []
    try:
        wifi.pull(dev, staging, cancelled=lambda: asked.append(1) or len(asked) > 1)
        check(False, "a cancelled read went on")
    except fmt.Cancelled:
        pass
    res, ch, exp, sent = sync(expect_reasons=False)
    check(loadable(sd) == before and all(os.path.isfile(os.path.join(sd, "anki", "decks", str(d), "cards.bin"))
                                         for d in (did, vid, sub)),
          f"a read that stopped half-way: the reader keeps its decks ({sorted(tree(sd, 'anki'))})")
    # A later change then goes out whole: this computer's copy has none of that export's files.
    note = col.get_card(cids[3]).note()
    note["Back"] = "after the card export"
    col.update_note(note)
    res, ch, exp, sent = sync(expect_reasons=True)
    check(set(exp.remade) == {did, vid, sub}, f"decks not on this computer's copy are made again: {exp.remade}")
    check(not any(u.endswith((".png", ".pxc")) for u in FakeReader.uploads),
          f"images the reader already has are not sent again: {FakeReader.uploads}")
    check(tree(sd, "anki") == tree(staging, "anki") and tree(sd, ".fonts") == tree(staging, ".fonts"),
          "the reader has the whole export")

    # 9. Another computer's unfinished send (no export.json, its marker): not taken for
    # this computer's; the reader is treated as having no decks, and gets them whole.
    os.remove(os.path.join(sd, "anki", "export.json"))
    json.dump({"export_id": "0123456789abcdef"}, open(os.path.join(sd, "anki", "sending.json"), "w"))
    wifi.pull(dev, staging)
    check(not os.path.exists(os.path.join(staging, "anki", "export.json")), "another computer's send is not finished here")
    try:  # and the sync is told, so that it asks before the decks are written anew (as for an SD card folder)
        readerdecks.read(col, staging)
        check(False, "another computer's unfinished send was read as a reader without decks")
    except readerdecks.ReaderDecksError as e:
        check(e.unfinished and "did not finish" in str(e), f"another computer's unfinished send is told: {e}")
    ch = compare(col, staging, state, roots, [])
    check(ch.full, f"the reader counts as empty: {ch.reasons}")
    exp = export_decks(col, roots, staging, state, changes=ch)
    wifi.push(dev, staging)
    check(loadable(sd)[0] == exp.export_id and "sending.json" not in os.listdir(os.path.join(sd, "anki")),
          "the reader has this computer's export, the stale marker is gone")

    # 9b. A reader left by miniAnki 1.0.x (file layout 4: one cards.bin, a media folder, a
    # merged log): its decks are made again in the new layout, the old files leave the
    # reader, and its merged log is moved to this computer.
    anki = os.path.join(sd, "anki")
    old = json.load(open(os.path.join(anki, "export.json")))
    old.update(version=4, export_id="feedfacefeedface")
    shutil.rmtree(os.path.join(anki, "decks"))
    os.remove(os.path.join(anki, "state.json"))
    json.dump(old, open(os.path.join(anki, "export.json"), "w"))
    os.makedirs(os.path.join(anki, "media"))
    for name in ("cards.bin", "text.bin", "media/a.png", "media/a.pxc", "reviews.merged-feedfacefeedface-3.log"):
        open(os.path.join(anki, name), "w").write("old")
    wifi.pull(dev, staging)
    check(open(os.path.join(staging, "anki", "cards.bin")).read() == "old" and
          not os.path.exists(os.path.join(staging, "anki", "text.bin")),
          "a 1.0.x reader: its cards.bin is read too (the cards' notes, decks and flags), not its text")
    res, ch, exp, sent = sync(expect_reasons=True)
    check(ch.full and ch.reasons == ["the reader's export is in an older format"], f"1.0.x reader: {ch.reasons}")
    check(sorted(os.listdir(anki)) == ["decks", "export.json", "firmware.txt", "state.json"],
          f"the 1.0.x files left the reader, its firmware.txt stays: {sorted(os.listdir(anki))}")
    check("legacy-reviews.merged-feedfacefeedface-3.log" in os.listdir(os.path.join(state, "logs")),
          "its merged log is kept on the computer")
    check(loadable(sd)[0] == exp.export_id and tree(sd, "anki") == tree(staging, "anki"), "the reader has the new layout")

    # 10. A reader whose /anki is someone else's folder is refused.
    shutil.move(os.path.join(sd, "anki"), os.path.join(tmp, "moved"))
    os.makedirs(os.path.join(sd, "anki"))
    open(os.path.join(sd, "anki", "notes.txt"), "w").write("mine")
    try:
        wifi.pull(dev, staging)
        check(False, "foreign folder accepted")
    except wifi.WifiError:
        pass

    # 11. No reader on the network: a clear error.
    try:
        wifi.Device("127.0.0.1:1", timeout=2, wait=0.05).status()
        check(False, "no error without a reader")
    except wifi.WifiError as e:
        check("File Transfer" in str(e), "error says to open File Transfer")

    srv.shutdown()
    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
