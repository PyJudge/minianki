"""Export and merge over Wi-Fi, through the reader's File Transfer web server.

The add-on keeps a local copy of the SD card's Anki files (the staging folder)
and works on it exactly as on a card in a card reader:
  pull()  brings what the reader itself writes (reviews.log, state.json) here,
  merge_log() / export_decks() run on the staging folder,
  push()  sends what changed back and removes what the export dropped.

The reader's HTTP server answers one request per connection (it sends
"Connection: close" and drops the client after each answer: arduino-esp32
WebServer.cpp), so an HTTP upload costs a connection and a multipart request per
file. Files therefore go over the reader's WebSocket upload (port 81), many over
one connection (Uploader), and by HTTP only when that port does not answer.
Besides: fewer files are sent (only the decks that changed), a dropped request
is tried again a few times, and a sync started again goes on from the last file sent.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from . import fmt, fontgen, readerstate

DEFAULT_HOST = "crosspoint.local"
MANIFEST = fmt.WIFI_MANIFEST  # in the staging folder, beside the SD files: the files sent, with their hashes
RETRIES = 3  # more tries of a request the network dropped, 2, 4 and 6 s apart


class WifiError(Exception):
    pass


class HttpError(WifiError):
    """The reader answered the request with an error."""


class CutShort(WifiError):
    """The reader's answer stopped part-way (a Wi-Fi drop)."""


class Device:
    """The few calls of CrossPoint's web server the add-on needs."""

    def __init__(self, host: str, timeout: float = 60, retries: int = RETRIES, wait: float = 2.0,
                 ws_port: int = 81):
        self.ws_port = ws_port  # the reader's WebSocket upload (CrossPointWebServer.h wsPort)
        self.notify = None  # notify(text): told when a request is tried again (push sets it)
        self.cancelled = None  # cancelled() -> bool: asked before a request is tried again
        self.clock = None  # the reader's clock at /api/status (UTC seconds), None: not told
        self.host = host.strip().rstrip("/")
        self.base = "http://" + self.host
        self.timeout = timeout
        self.retries = retries
        self.wait = wait
        self._addr: str | None = None

    def _resolved(self) -> str:
        """The host's IPv4 address, looked up once. macOS takes 5 s per request to
        resolve "crosspoint.local" (it waits for an IPv6 answer the reader never
        gives), which made sending 30 small files take minutes."""
        if self._addr is None:
            name, _, port = self.host.partition(":")
            try:
                ip = socket.getaddrinfo(name, int(port or 80), socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
                self._addr = ip + (":" + port if port else "")
            except (OSError, ValueError):
                return self.host  # let the request report it
        return self._addr

    def _call(self, method: str, path: str, query: dict | None = None, body: bytes | None = None,
              ctype: str | None = None) -> bytes:
        """One request. A dropped connection or an answer cut short is tried again
        `retries` times (every request here may be repeated: uploads overwrite, a
        folder or file already made or gone is fine). An answer from the reader that
        says no (an HTTP error) is not."""
        for attempt in range(self.retries + 1):
            try:
                return self._once(method, path, query, body, ctype)
            except HttpError:
                raise
            except WifiError:
                if attempt == self.retries:
                    raise
                self.again(attempt)
        raise AssertionError("unreachable")

    def again(self, attempt: int) -> None:
        """Before another try: says so, waits, and stops as soon as the user cancels."""
        if self.notify is not None and not (self.cancelled is not None and self.cancelled()):
            self.notify(f"The reader does not answer: trying again ({attempt + 1} of {self.retries})...")
        until = time.time() + self.wait * (attempt + 1)
        while True:
            if self.cancelled is not None and self.cancelled():
                raise fmt.Cancelled()
            left = until - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 0.2))

    def _once(self, method: str, path: str, query: dict | None, body: bytes | None, ctype: str | None) -> bytes:
        url = "http://" + self._resolved() + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(url, data=body, method=method)
        if ctype:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise HttpError(f"{method} {path}: {e.code} {e.read().decode('utf-8', 'replace').strip()}") from e
        except http.client.HTTPException as e:  # e.g. IncompleteRead: the answer stopped short
            raise CutShort(f"{method} {path}: the reader's answer was cut short ({e!r}). Sync again.") from e
        except OSError as e:
            self._addr = None  # the reader may have joined again with another address
            raise WifiError(f"Cannot reach the reader at {self.base} ({e}). Open File Transfer on the reader and "
                            "check that it is on the same Wi-Fi as this computer.") from e

    def status(self) -> dict:
        return json.loads(self._call("GET", "/api/status"))

    def listdir(self, path: str) -> dict[str, dict] | None:
        """name -> {size, isDirectory}; None when the folder does not exist."""
        for attempt in (1, 2):
            try:
                items = json.loads(self._call("GET", "/api/files", {"path": path}))
                break
            except (CutShort, ValueError):
                # A long listing (thousands of images) cut short by a Wi-Fi drop: ask once more.
                if attempt == 2:
                    raise WifiError(f"The reader's list of {path} arrived cut short twice. Sync again.") from None
            except WifiError as e:
                # Only "not found" means no folder (the reader answers [] for one anyway). Any
                # other error must stop the sync: taken as "nothing there", it would replace the
                # reader's decks with none.
                if ": 404 " in str(e):
                    return None
                raise
        return {it["name"]: it for it in items}

    def download(self, path: str) -> bytes:
        return self._call("GET", "/download", {"path": path})

    def mkdir(self, parent: str, name: str) -> None:
        try:
            self._call("POST", "/mkdir", body=urllib.parse.urlencode({"path": parent, "name": name}).encode(),
                       ctype="application/x-www-form-urlencoded")
        except WifiError as e:
            if "exists" not in str(e):
                raise

    def delete(self, paths: list[str]) -> None:
        """Deletes files and empty folders; one already gone is fine."""
        for i in range(0, len(paths), 20):
            try:
                self._call("POST", "/delete",
                           body=urllib.parse.urlencode({"paths": json.dumps(paths[i:i + 20])}).encode(),
                           ctype="application/x-www-form-urlencoded")
            except HttpError as e:
                # "Failed to delete some items: /a (not found); /b (deletion failed); "
                failed = [f for f in str(e).split("items:", 1)[-1].split(";") if f.strip()]
                if "items:" not in str(e) or not all(f.strip().endswith("(not found)") for f in failed):
                    raise

    def upload(self, folder: str, name: str, data: bytes) -> None:
        self._call("POST", "/upload", {"path": folder, "overwrite": "1"}, *_multipart(name, data))

    def upload_font(self, family: str, name: str, data: bytes) -> None:
        # /upload cannot reach dot folders (.fonts); the font installer can.
        try:
            self._call("POST", "/api/fonts/upload", {"family": family}, *_multipart(name, data))
        except WifiError as e:
            if ": 404 " in str(e):
                raise WifiError("The reader's firmware cannot receive fonts over Wi-Fi. Install the miniAnki "
                                "firmware first (Settings > System > SD Card Firmware Update).") from e
            raise

    def delete_font(self, family: str) -> None:
        try:
            self._call("POST", "/api/fonts/delete", body=json.dumps({"family": family}).encode(),
                       ctype="application/json")
        except WifiError as e:
            if "Cannot reach" in str(e):
                raise


class _Busy(WifiError):
    """The reader's upload channel is taken (an upload that died is still held): try again."""


class Uploader:
    """Sends files to the reader. The fast way is its WebSocket upload (port 81,
    CrossPointWebServer.cpp onWebSocketEvent): one connection for all the files,
    "START:<name>:<size>:<folder>" -> "READY" -> the bytes -> "DONE", one file after
    another. An HTTP upload costs a new connection and a multipart request per file,
    which is most of the second a small file takes. When that port does not answer,
    every file goes by HTTP upload instead.

    The WebSocket upload does not replace a file: one that is there is deleted first
    (so, unlike the HTTP upload, the file is missing for a moment; push() replaces
    files only while the reader has no export.json)."""

    CHUNK = 4096  # as the reader's own upload page sends (the server takes frames up to 15 KB)

    def __init__(self, dev: Device):
        self.dev = dev
        self.sock: socket.socket | None = None
        self.buf = b""
        self.http_only = False
        self.connections = 0

    @property
    def fast(self) -> bool:
        """Whether files go over the WebSocket (decided at the first file)."""
        if self.sock is None and not self.http_only:
            try:
                self._connect()
            except (OSError, WifiError):
                self.http_only = True  # no such port on this reader (or network): HTTP it is
        return not self.http_only

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock, self.buf = None, b""

    def put(self, folder: str, name: str, data: bytes, make_folder) -> None:
        """Writes `data` as <folder>/<name> on the reader. `make_folder(folder)` makes
        the folder (and its parents) by HTTP when the reader has not got it."""
        if not self.fast:
            make_folder(folder)
            self.dev.upload(folder or "/", name, data)
            return
        for attempt in range(self.dev.retries + 1):
            try:
                if self.sock is None:
                    self._connect()
                self._put(folder or "/", name, data, make_folder)
                return
            except HttpError:
                raise
            except (OSError, WifiError) as e:
                # The connection dropped, or the reader still holds an upload that died:
                # a new connection, a bounded number of times.
                self.close()
                if isinstance(e, WifiError) and not isinstance(e, (CutShort, _Busy)):
                    raise
                if attempt == self.dev.retries:
                    raise WifiError(f"Sending {name} to the reader stopped ({e}). Open File Transfer on the "
                                    "reader and check that it is on the same Wi-Fi as this computer.") from e
                self.dev.again(attempt)

    def _put(self, folder: str, name: str, data: bytes, make_folder) -> None:
        path = folder.rstrip("/") + "/" + name
        for again in (True, True, False):
            self._send(0x1, f"START:{name}:{len(data)}:{folder}".encode())
            answer = self._text()
            if answer == "READY":
                break
            if answer == "DONE":  # an empty file is done at once
                return
            if answer.startswith("ERROR:File already exists") and again:
                self.dev.delete([path])
            elif answer.startswith("ERROR:Failed to create file") and again:
                make_folder(folder)  # a reader that does not make the folder itself
            elif answer.startswith("ERROR:Upload already in progress"):
                raise _Busy(answer)
            else:
                raise HttpError(f"upload of {path}: {answer}")
        for i in range(0, len(data), self.CHUNK):
            self._send(0x2, data[i:i + self.CHUNK])
        while True:
            answer = self._text()
            if answer == "DONE":
                return
            if not answer.startswith("PROGRESS:"):
                raise HttpError(f"upload of {path}: {answer}")

    # --- a WebSocket client, as little of RFC 6455 as this needs ---

    def _connect(self) -> None:
        host = self.dev._resolved().partition(":")[0]
        sock = socket.create_connection((host, self.dev.ws_port), timeout=min(self.dev.timeout, 10))
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{self.dev.ws_port}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
                         .encode())
            head = b""
            while b"\r\n\r\n" not in head:
                part = sock.recv(1024)
                if not part:
                    raise CutShort("the reader closed the upload connection")
                head += part
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                raise WifiError("the reader's port does not speak WebSocket")
            sock.settimeout(self.dev.timeout)
        except BaseException:
            sock.close()
            raise
        self.sock, self.buf = sock, head.split(b"\r\n\r\n", 1)[1]
        self.connections += 1

    def _send(self, opcode: int, payload: bytes) -> None:
        n = len(payload)
        head = bytes([0x80 | opcode]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big")
                                         if n < 65536 else bytes([0x80 | 127]) + n.to_bytes(8, "big"))
        key = os.urandom(4)  # a client masks what it sends
        mask = (key * (n // 4 + 1))[:n]
        masked = (int.from_bytes(payload, "big") ^ int.from_bytes(mask, "big")).to_bytes(n, "big") if n else b""
        self.sock.sendall(head + key + masked)

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            part = self.sock.recv(65536)
            if not part:
                raise CutShort("the reader closed the upload connection")
            self.buf += part
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _text(self) -> str:
        """The next text message from the reader (pings are answered)."""
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = int.from_bytes(self._read(2), "big")
            elif n == 127:
                n = int.from_bytes(self._read(8), "big")
            payload = self._read(n)
            opcode = b0 & 0x0F
            if opcode == 0x1:
                return payload.decode("utf-8", "replace")
            if opcode == 0x9:
                self._send(0xA, payload)
            elif opcode == 0x8:
                raise CutShort("the reader closed the upload connection")


ANKI = "/" + fmt.SD_DIR
EXPORT = ANKI + "/export.json"
# While a new export is being sent the reader has no export.json; this file names the
# export being sent, so the computer that sent it (and only that one) finishes it.
SENDING = ANKI + "/sending.json"
IMAGE_TYPES = (".png", ".pxc")
# What the reader changes itself and the add-on reads: brought here by every pull.
READER_FILES = ("reviews.log", "state.json")
# Manifest keys that are not paths: the id of the export this computer last saw whole on
# the reader, and the font whose files are being sent (the reader's old font is removed
# once, before the first of them; a send taken up again goes on with the rest).
ON_READER = "@reader"
FONT = "@font"


def _multipart(name: str, data: bytes) -> tuple[bytes, str]:
    b = "----x4proanki" + secrets.token_hex(8)
    head = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode()
    return head + data + f"\r\n--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}"


def _sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_manifest(root: str) -> dict:
    try:
        with open(os.path.join(root, MANIFEST), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_manifest(root: str, files: dict) -> None:
    tmp = os.path.join(root, MANIFEST + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(files, f)
    os.replace(tmp, os.path.join(root, MANIFEST))


def _local_files(root: str) -> dict[str, str]:
    """SD path ("/anki/export.json") -> local path, for everything an export writes."""
    out = {}
    launcher = os.path.join(root, fmt.LAUNCHER)
    if os.path.isfile(launcher):
        out["/" + fmt.LAUNCHER] = launcher
    for top in (fmt.SD_DIR, os.path.join(".fonts", fontgen.FAMILY)):
        base = os.path.join(root, top)
        for dirpath, _dirs, files in os.walk(base):
            for name in files:
                p = os.path.join(dirpath, name)
                out["/" + os.path.relpath(p, root).replace(os.sep, "/")] = p
    return out


def _forget_export(root: str) -> None:
    """Removes the staging folder's export: /anki, the font and the launcher."""
    local_dir = os.path.join(root, fmt.SD_DIR)
    shutil.rmtree(local_dir, ignore_errors=True)
    shutil.rmtree(local_dir + ".old", ignore_errors=True)  # never brought back as the reader's
    shutil.rmtree(os.path.join(root, ".fonts", fontgen.FAMILY), ignore_errors=True)
    shutil.rmtree(os.path.join(root, ".fonts", fontgen.FAMILY + ".new"), ignore_errors=True)
    if os.path.isfile(os.path.join(root, fmt.LAUNCHER)):
        os.remove(os.path.join(root, fmt.LAUNCHER))


def resuming(root: str, export_id: str) -> bool:
    """A send of this export from this folder stopped part-way (the reader has no
    export.json and is told this export is on its way): the next push sends the rest."""
    try:
        with open(os.path.join(root, fmt.SD_DIR, "export.json"), encoding="utf-8") as f:
            here = json.load(f).get("export_id")
    except (OSError, ValueError):
        return False
    return here == export_id and _load_manifest(root).get(SENDING) == export_id


def forget_sent(root: str, keep_images: bool = True) -> None:
    """Makes the next push send every file again (but the images, which never change
    under one name): for when the reader's files may differ from what was last
    sent (a backup put back)."""
    _save_manifest(root, {sd: h for sd, h in _load_manifest(root).items()
                          if sd == ON_READER or (keep_images and sd.endswith(IMAGE_TYPES))})


def _drop_unsent(root: str, manifest: dict) -> None:
    """The staging folder holds an export that never replaced the one on the reader (its
    send died before the reader's export.json was removed). What differs from the files
    the reader has is dropped here and from the list of sent files, so nothing of that
    export is taken for the reader's: those decks are made again. Images stay (an image
    never changes under one name), and what was already sent of them is not sent again."""
    local = _local_files(root)
    unsent = [sd for sd, path in local.items() if not sd.endswith(IMAGE_TYPES) and manifest.get(sd) != _sha1(path)]
    for sd in unsent + [sd for sd in manifest if sd.startswith("/") and sd not in local]:
        manifest.pop(sd, None)
    manifest.pop(FONT, None)  # a font made after this replaces the reader's whole
    _save_manifest(root, manifest)  # the list first: it never names a file this folder has lost (see pull)
    for sd in unsent:
        os.remove(local[sd])


def pull(dev: Device, root: str, progress=lambda _t: None, cancelled=lambda: False) -> None:
    """Makes the staging folder's /anki match the reader's for what the add-on reads:
    export.json, state.json and reviews.log (and the logs miniAnki 1.0.x left there).
    The reader's cards are not read: this computer keeps their state (readerstate).
    `cancelled()`: asked at the start, between files and before a request is tried again
    (fmt.Cancelled is raised; the next pull reads everything again)."""
    progress("Listing the reader's Anki folder...")
    dev.notify, dev.cancelled = progress, cancelled  # a request tried again says so
    try:
        _pull(dev, root, progress, cancelled)
    finally:
        dev.notify = dev.cancelled = None


def _pull(dev: Device, root: str, progress, cancelled) -> None:
    if cancelled():  # before anything is asked of the reader, and between its files below
        raise fmt.Cancelled()
    os.makedirs(root, exist_ok=True)
    local_dir = os.path.join(root, fmt.SD_DIR)
    remote = dev.listdir(ANKI)
    if remote is None:  # nothing on the reader yet (or the card was wiped): start clean
        _save_manifest(root, {})
        _forget_export(root)
        return
    files = {n for n, it in remote.items() if not it.get("isDirectory")}
    if remote and not any(n in remote for n in readerstate.OURS):
        raise WifiError(f"The reader's /{fmt.SD_DIR} folder was not written by this add-on. Rename or move it "
                        "first (it is never replaced).")
    manifest = _load_manifest(root)
    local_export = os.path.join(local_dir, "export.json")
    here = open(local_export, "rb").read() if os.path.isfile(local_export) else None

    def export_id(data: bytes | None):
        try:
            return json.loads(data).get("export_id") if data else None
        except (ValueError, AttributeError):
            return None

    there = dev.download(EXPORT) if "export.json" in files else None
    if there is not None:
        # Without its list of sent files (lost, unreadable) this folder cannot be told from
        # the reader's files: its copies of the cards would go out over the reader's newer ones.
        same_export = there == here and EXPORT in manifest
        if same_export:
            manifest[ON_READER] = export_id(there)
    else:
        # A send from here that did not finish: the reader has no export.json (removed
        # before its files changed, sent last) and says which export was on its way.
        # It cannot study then, so it has nothing new but its log: this export is kept
        # and the next push sends the rest.
        marker = dev.download(SENDING) if "sending.json" in files else None
        sending = export_id(marker)
        same_export = here is not None and sending is not None and sending == export_id(here)
        if same_export:
            return  # nothing to read: what the reader still has of its old export was merged before
    if not same_export:
        # From here to the list being saved below nothing is asked of the reader, and the
        # list of sent files is saved before files leave this folder: a read that stops
        # (Esc, the Wi-Fi) must never leave a list naming files this folder no longer has,
        # or the next push would take them for dropped and delete them on the reader.
        if there is not None and export_id(there) is not None and export_id(there) == manifest.get(ON_READER):
            _drop_unsent(root, manifest)
        else:
            # Exported from elsewhere (another computer, a card reader), or nothing whole
            # there: this folder's decks, font and launcher were another export's.
            manifest = {}
            _save_manifest(root, manifest)
            _forget_export(root)
        os.makedirs(local_dir, exist_ok=True)
        if there is not None:
            with open(local_export, "wb") as f:
                f.write(there)
            manifest[EXPORT] = hashlib.sha1(there).hexdigest()
        elif os.path.exists(local_export):
            os.remove(local_export)
        manifest[ON_READER] = export_id(there)
        if there is None and any(n in remote for n in ("sending.json", fmt.DECKS_DIR, "cards.bin")):
            # Deck files or a marker without export.json: a send from another computer (or
            # from this one, its list lost) that did not finish. The marker is left here so
            # that the sync says so and asks, as for an SD card folder (readerdecks.read).
            with open(os.path.join(local_dir, "sending.json"), "wb") as f:
                f.write(marker or b"{}")
        _save_manifest(root, manifest)
    os.makedirs(local_dir, exist_ok=True)
    legacy = [n for n in files if n.startswith(("reviews.merged-", "reviews.discarded-")) and n.endswith(".log")]
    try:
        old_layout = there is not None and json.loads(there).get("version", 0) < fmt.FORMAT_VERSION
    except (ValueError, AttributeError):
        old_layout = False
    if old_layout and "cards.bin" in files:
        # A reader left by miniAnki 1.0.x: its one cards.bin tells each card's note, deck and
        # flag, which a 1.0.0 snapshot on this computer does not hold (readerstate.from_legacy).
        legacy.append("cards.bin")
    for name in [n for n in READER_FILES if n in files] + legacy:
        if cancelled():
            raise fmt.Cancelled()
        progress(f"Downloading {name}...")
        data = dev.download(f"{ANKI}/{name}")
        with open(os.path.join(local_dir, name), "wb") as f:
            f.write(data)
        manifest[f"{ANKI}/{name}"] = hashlib.sha1(data).hexdigest()
    # What the reader no longer has (a log removed by hand, a state never written) is gone here too.
    for name in READER_FILES:
        if name not in files and os.path.exists(os.path.join(local_dir, name)):
            os.remove(os.path.join(local_dir, name))
            manifest.pop(f"{ANKI}/{name}", None)
    _save_manifest(root, manifest)


def _remove_folder(dev: Device, path: str) -> None:
    """Removes a folder of the reader with whatever is left in it (the reader deletes
    only empty folders)."""
    left = dev.listdir(path) or {}
    for name, it in left.items():
        if it.get("isDirectory"):
            _remove_folder(dev, f"{path}/{name}")
    dev.delete([f"{path}/{name}" for name, it in left.items() if not it.get("isDirectory")])
    dev.delete([path])


def _keep_only(dev: Device, folder: str, names: set[str]) -> None:
    """Removes from a folder of the reader everything not in `names`."""
    for name, it in (dev.listdir(folder) or {}).items():
        if name not in names:
            _remove_folder(dev, f"{folder}/{name}") if it.get("isDirectory") else dev.delete([f"{folder}/{name}"])


def push(dev: Device, root: str, progress=lambda _t: None, cancelled=lambda: False) -> int:
    """Sends changed files to the reader and removes files the staging folder no
    longer has. Returns the number of files sent.

    Order (the same as exporter._commit on a card): new images first (they only add
    names, the export on the reader does not use them); then, for a new export, the
    reader's export.json is removed before anything it is read with changes (font,
    cards, text, state), what the new export does not have is removed, and the new
    export.json is sent last. A send that dies leaves either the old export whole or
    none ("Transfer not finished"), never an export with another one's font. The
    list of sent files is saved as they go (at least every second, and when the push
    ends or fails): the next push sends only the rest."""
    manifest = _load_manifest(root)
    uploader = Uploader(dev)
    dev.notify, dev.cancelled = progress, cancelled
    try:
        return _push(dev, root, manifest, uploader, progress, cancelled)
    finally:
        dev.notify = dev.cancelled = None
        uploader.close()
        _save_manifest(root, manifest)


def _push(dev: Device, root: str, manifest: dict, uploader: Uploader, progress, cancelled) -> int:
    local = _local_files(root)
    want = {sd: _sha1(p) for sd, p in local.items()}
    changed = [sd for sd in sorted(want) if manifest.get(sd) != want[sd]]
    gone = [sd for sd in sorted(manifest) if sd.startswith("/") and sd not in want and sd != SENDING]
    font_prefix = f"/.fonts/{fontgen.FAMILY}/"
    new_export = EXPORT in changed
    made = {""}  # folders the reader has: those of the files sent before
    for sd in manifest:
        parts = sd.split("/")[:-1]
        made.update("/".join(parts[:k]) for k in range(1, len(parts) + 1))
    listed: dict[str, dict] = {}
    sent = 0
    saved = time.time()

    def folder_for(folder: str) -> None:
        if folder in made:
            return
        parent, name = folder.rsplit("/", 1)
        folder_for(parent)
        dev.mkdir(parent or "/", name)
        made.add(folder)

    def send(sd: str, n: int, total: int) -> None:
        nonlocal sent, saved
        if cancelled():  # between files: the next push goes on from here
            raise fmt.Cancelled()
        progress(f"Uploading changed files... {n}/{total}")
        folder, name = sd.rsplit("/", 1)
        size = os.path.getsize(local[sd])
        if sd.endswith(IMAGE_TYPES) and sd not in manifest:
            # An image this computer does not know it sent (a lost list, a backup put
            # back): one of that name and size on the reader is the same image.
            if folder not in listed:
                listed[folder] = dev.listdir(folder) or {}
            if listed[folder].get(name, {}).get("size") == size:
                manifest[sd] = want[sd]
                return
        with open(local[sd], "rb") as f:
            data = f.read()
        if sd.startswith(font_prefix):
            dev.upload_font(fontgen.FAMILY, name, data)  # the font folder is reached by its own call only
        else:
            uploader.put(folder, name, data, folder_for)
        manifest[sd] = want[sd]
        sent += 1
        if time.time() - saved > 1:
            _save_manifest(root, manifest)
            saved = time.time()

    images = [sd for sd in changed if sd.endswith(IMAGE_TYPES)]
    font_files = [sd for sd in sorted(want) if sd.startswith(font_prefix)]
    font_changed = any(sd in changed for sd in font_files)
    font_id = hashlib.sha1("".join(want[sd] for sd in font_files).encode()).hexdigest()
    # The old font goes whole before the new one comes (the set of sizes may have changed),
    # once: a send of the same font taken up again sends only its files not sent yet.
    clear_font = font_changed and manifest.get(FONT) != font_id
    rest = [sd for sd in changed if sd not in images and sd != EXPORT and not sd.startswith(font_prefix)]
    total = len(changed) + (len(font_files) - sum(sd in changed for sd in font_files) if clear_font else 0)
    n = 0
    for sd in images:
        n += 1
        send(sd, n, total)
    _save_manifest(root, manifest)
    if new_export:
        if cancelled():  # the last moment the reader still has its old export whole
            raise fmt.Cancelled()
        with open(local[EXPORT], "rb") as f:
            export_id = json.load(f).get("export_id")
        uploader.put(ANKI, "sending.json", json.dumps({"export_id": export_id}).encode(), folder_for)
        manifest[SENDING] = export_id
        dev.delete([EXPORT])
        manifest.pop(EXPORT, None)
        _save_manifest(root, manifest)
        if uploader.fast:
            # The WebSocket upload does not replace files: those to be replaced go first,
            # twenty to a request (the reader has no export.json now).
            dev.delete([sd for sd in rest if sd in manifest])
    if clear_font:
        dev.delete_font(fontgen.FAMILY)
        for sd in font_files:
            manifest.pop(sd, None)
        manifest[FONT] = font_id
        _save_manifest(root, manifest)
    for sd in font_files:
        if manifest.get(sd) != want[sd]:
            n += 1
            send(sd, n, total)
    for sd in rest:
        n += 1
        send(sd, n, total)

    # Remove what the staging folder dropped: the merged log, the folders of decks that
    # left the reader or were made again without some images, files of an older layout.
    if gone:
        progress("Removing files the reader no longer needs...")
        dev.delete(gone)
        folders = {sd.rsplit("/", 1)[0] for sd in gone}
        kept = {sd.rsplit("/", 1)[0] for sd in want}
        for folder in sorted(folders - kept, key=len, reverse=True):
            if folder.startswith(ANKI + "/") and not any(k.startswith(folder + "/") for k in kept):
                _remove_folder(dev, folder)
        for sd in gone:
            manifest.pop(sd, None)
        _save_manifest(root, manifest)
    if new_export:
        # Whatever else the reader has under /anki is an older export's (also files this
        # computer has no list of): removed before the new export.json makes it loadable.
        tops = {sd[len(ANKI) + 1:].split("/")[0] for sd in want if sd.startswith(ANKI + "/")} | {
            "sending.json", fmt.FIRMWARE_FILE}  # the reader's own note of its firmware stays
        _keep_only(dev, ANKI, tops)
        decks = f"{ANKI}/{fmt.DECKS_DIR}"
        if fmt.DECKS_DIR in tops:
            _keep_only(dev, decks, {sd[len(decks) + 1:].split("/")[0] for sd in want if sd.startswith(decks + "/")})
        for folder in sorted({sd.rsplit("/", 1)[0] for sd in rest if sd.startswith(decks + "/")}):
            # A deck made again: its files and its image subfolders (images in them that the
            # export dropped went with the list of sent files above).
            _keep_only(dev, folder, {sd[len(folder) + 1:].split("/")[0] for sd in want if sd.startswith(folder + "/")})
        send(EXPORT, total, total)
        manifest[ON_READER] = export_id
        _save_manifest(root, manifest)
    if SENDING in manifest and EXPORT in manifest:
        dev.delete([SENDING])
        manifest.pop(SENDING, None)
    _save_manifest(root, manifest)
    return sent
