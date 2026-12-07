"""Wi-Fi export and merge against a stand-in for the reader's web server
(same routes and rules as firmware/src/network/CrossPointWebServer.cpp).

    python tools/test_wifi.py      (Anki oracle venv, like test_merge.py)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge_edges import Reader  # noqa: E402
from x4proanki import wifi  # noqa: E402
from x4proanki.exporter import PendingReviewsError, export_decks, export_needed  # noqa: E402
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
    uploads: list[str] = []
    fail_upload: str | None = None

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _q(self):
        u = urllib.parse.urlparse(self.path)
        return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

    def _local(self, p):
        return os.path.join(self.sd, p.lstrip("/"))

    def do_GET(self):
        path, q = self._q()
        if path == "/api/status":
            return self._send(200, json.dumps({"device": self.device}).encode(), "application/json")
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

    def do_POST(self):
        path, q = self._q()
        body = self._body()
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
            for p in json.loads(form["paths"]):
                lp = self._local(p)
                if os.path.isdir(lp):
                    os.rmdir(lp)
                elif os.path.exists(lp):
                    os.remove(lp)
            return self._send(200, b"All items deleted successfully")
        if path == "/upload":
            name, data = self._file_part(body)
            if name == FakeReader.fail_upload:  # the reader leaves File Transfer mid-send
                FakeReader.fail_upload = None
                return self._send(500, b"Transfer interrupted")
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
            d = os.path.join(self.sd, ".fonts", q["family"])
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, name), "wb").write(data)
            self.uploads.append(f"/.fonts/{q['family']}/{name}")
            return self._send(200, b'{"ok":true}', "application/json")
        if path == "/api/fonts/delete":
            shutil.rmtree(os.path.join(self.sd, ".fonts", json.loads(body)["family"]), ignore_errors=True)
            return self._send(200, b"{}")
        self._send(404)


def tree(root):
    out = {}
    for dp, _ds, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, root)] = open(p, "rb").read()
    return out


def main() -> int:
    from anki.collection import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    m = col.models.by_name("Basic")
    did = col.decks.id("W")
    png = os.path.join(col.media.dir(), "dot.png")
    from PyQt6.QtGui import QImage
    from x4proanki import fontgen
    fontgen.ensure_app()
    img = QImage(40, 20, QImage.Format.Format_RGB32)
    img.fill(0x808080)
    img.save(png, "PNG")
    for i in range(4):
        n = col.new_note(m)
        n["Front"], n["Back"] = f"q{i}", f"a{i} <img src=dot.png>" if i == 0 else f"a{i}"
        col.add_note(n, did)
    cids = sorted(col.find_cards('"deck:W"'))
    time.sleep(1.1)  # notes added in an earlier second than the export (export_needed)

    sd = os.path.join(tmp, "reader-sd")
    os.makedirs(os.path.join(sd, "books"))
    open(os.path.join(sd, "books", "keep.epub"), "w").write("x")
    FakeReader.sd = sd
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeReader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dev = wifi.Device(f"127.0.0.1:{srv.server_port}")
    state, staging = os.path.join(tmp, "state"), os.path.join(tmp, "staging")

    # 1. First export over Wi-Fi gives the reader the same files as a card-reader export.
    wifi.pull(dev, staging)
    rep = export_decks(col, [did], staging, state)
    sent = wifi.push(dev, staging)
    direct = os.path.join(tmp, "direct")
    export_decks(col, [did], direct, os.path.join(tmp, "state2"))
    got, exp = tree(sd), tree(direct)
    check(set(got) - {os.path.join("books", "keep.epub")} == set(exp), f"same files: {sorted(set(got) ^ set(exp))}")
    for k in ("anki/cards.bin", "anki/text.bin"):
        check(got.get(k) == open(os.path.join(staging, k), "rb").read(), f"{k} sent intact")
    check(any(k.startswith(".fonts/") for k in got), "font sent")
    check(os.path.exists(os.path.join(sd, "books", "keep.epub")), "other files on the reader untouched")
    print("export 1:", sent, "files sent")

    # 2. The reader studies; it also writes its own state and an image cache.
    reader = Reader(sd, rep.export_id)
    now = int(time.time() * 1000)
    for i, cid in enumerate(cids[:2]):
        reader.answer(cid, 3, now + i * 1000)
    reader.write()
    open(os.path.join(sd, "anki", "state.json"), "w").write("{}")
    media = [f for f in os.listdir(os.path.join(sd, "anki", "media")) if f.endswith(".png")]
    open(os.path.join(sd, "anki", "media", media[0][:-4] + ".pxc"), "w").write("cache")

    # Export with unmerged reviews on the reader is refused, as with a card.
    wifi.pull(dev, staging)
    try:
        export_decks(col, [did], staging, state)
        check(False, "export over unmerged reviews was not refused")
    except PendingReviewsError:
        pass

    # 3. Merge over Wi-Fi.
    wifi.pull(dev, staging)
    res = merge_log(col, staging, state)
    FakeReader.uploads = []
    wifi.push(dev, staging)
    print("merge:", res, "sent", FakeReader.uploads)
    check(res.reviews == 2 and res.applied == 2, f"two reviews merged ({res})")
    names = os.listdir(os.path.join(sd, "anki"))
    check("reviews.log" not in names, "reviews.log removed from the reader")
    check(any(n.startswith("reviews.merged-") for n in names), "merged log on the reader")
    check("state.json" in names, "merge keeps the reader's state.json")
    check(len(FakeReader.uploads) == 1, "merge sends only the merged log")
    check(export_needed(col, staging, state, [did], []) == [],
          f"reader reviews only: decks not made again ({export_needed(col, staging, state, [did], [])})")
    check(col.db.scalar("select count() from revlog") == 2, "two reviews in Anki")

    # Merging again changes nothing.
    wifi.pull(dev, staging)
    res2 = merge_log(col, staging, state)
    wifi.push(dev, staging)
    check(res2.reviews == 0, "nothing merged twice")

    # 4. Export again: unchanged images are not sent again; the reader's cache of them stays.
    wifi.pull(dev, staging)
    FakeReader.uploads = []
    export_decks(col, [did], staging, state)
    wifi.push(dev, staging)
    print("export 2 sent:", FakeReader.uploads)
    check(not any("/media/" in u for u in FakeReader.uploads), "unchanged image not resent")
    names = os.listdir(os.path.join(sd, "anki"))
    check("state.json" not in names, "new export drops the reader's old state.json, as with a card")
    check(any(n.endswith(".pxc") for n in os.listdir(os.path.join(sd, "anki", "media"))), "image cache kept")
    check(any(n.startswith("reviews.merged-") for n in names), "merged logs kept")
    check(json.load(open(os.path.join(sd, "anki", "export.json")))["export_id"] ==
          json.load(open(os.path.join(staging, "anki", "export.json")))["export_id"], "reader has the new export")

    # 4b. A send cut off while the cards are replaced: images and fonts went first,
    # export.json is hidden only for cards.bin/text.bin, and Sync finishes the send
    # without starting over.
    n = col.new_note(col.models.by_name("Basic"))
    n["Front"], n["Back"] = "new", "card"
    col.add_note(n, did)
    wifi.pull(dev, staging)
    export_decks(col, [did], staging, state)
    FakeReader.uploads = []
    FakeReader.fail_upload = "text.bin"
    try:
        wifi.push(dev, staging)
        check(False, "interrupted send reported no error")
    except wifi.WifiError:
        pass
    sent = FakeReader.uploads
    check(sent and sent[-1] == "/anki/cards.bin", f"cards.bin is among the last files sent: {sent}")
    check(all(u.startswith("/anki/media/") or u.startswith("/.fonts/") or u == "/Anki.x3anki"
              for u in sent[:-1]), "images and fonts sent before the cards")
    check(not os.path.exists(os.path.join(sd, "anki", "export.json")), "old export hidden while the cards change")
    FakeReader.uploads = []
    wifi.pull(dev, staging)
    check(os.path.exists(os.path.join(staging, "anki", "export.json")), "unfinished send: this export is kept")
    wifi.push(dev, staging)
    check(FakeReader.uploads == ["/anki/text.bin", "/anki/export.json"], f"only the rest is sent: {FakeReader.uploads}")
    check(json.load(open(os.path.join(sd, "anki", "export.json")))["export_id"] ==
          json.load(open(os.path.join(staging, "anki", "export.json")))["export_id"], "reader has the finished export")

    # 4c. Exported to the reader's SD card from this computer (new characters, so a new
    # font), then a Wi-Fi sync with nothing new in Anki: the reader's export is kept, and
    # the staging folder's fonts from the earlier Wi-Fi export must not replace its font.
    n = col.new_note(col.models.by_name("Basic"))
    n["Front"], n["Back"] = "日本語", "かな"
    col.add_note(n, did)
    export_decks(col, [did], sd, state)  # written straight onto the reader's card
    font_dir = os.path.join(sd, ".fonts", "X3Anki")
    font_before = {f: open(os.path.join(font_dir, f), "rb").read() for f in os.listdir(font_dir)}
    launcher_before = open(os.path.join(sd, "Anki.x3anki"), "rb").read()
    wifi.pull(dev, staging)
    why = export_needed(col, staging, state, [did], [])
    FakeReader.uploads = []
    wifi.push(dev, staging)
    font_after = {f: open(os.path.join(font_dir, f), "rb").read() for f in os.listdir(font_dir)}
    check(why == [] and FakeReader.uploads == [], f"SD-card export kept over Wi-Fi: nothing sent ({why}, "
          f"{FakeReader.uploads})")
    check(font_after == font_before and open(os.path.join(sd, "Anki.x3anki"), "rb").read() == launcher_before,
          "the reader's font and launcher stay those of its export")

    # 5. A reader whose /anki is someone else's folder is refused.
    shutil.move(os.path.join(sd, "anki"), os.path.join(tmp, "moved"))
    os.makedirs(os.path.join(sd, "anki"))
    open(os.path.join(sd, "anki", "notes.txt"), "w").write("mine")
    try:
        wifi.pull(dev, staging)
        check(False, "foreign folder accepted")
    except wifi.WifiError:
        pass

    # 6. No reader on the network: a clear error.
    try:
        wifi.Device("127.0.0.1:1", timeout=2).status()
        check(False, "no error without a reader")
    except wifi.WifiError as e:
        check("File Transfer" in str(e), "error says to open File Transfer")

    srv.shutdown()
    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
