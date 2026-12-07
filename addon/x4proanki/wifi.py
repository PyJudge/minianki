"""Export and merge over Wi-Fi, through the reader's File Transfer web server.

The add-on keeps a local copy of the SD card's Anki files (the staging folder)
and works on it exactly as on a card in a card reader:
  pull()  brings the reader's reviews.log (the only file the reader adds to) here,
  export_decks() / merge_log() run on the staging folder,
  push()  sends what changed back and removes what the export dropped.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import urllib.error
import urllib.parse
import urllib.request

from . import fmt, fontgen

DEFAULT_HOST = "crosspoint.local"
MANIFEST = "wifi-manifest.json"  # in the staging folder, beside the SD files


class WifiError(Exception):
    pass


class CutShort(WifiError):
    """The reader's answer stopped part-way (a Wi-Fi drop)."""


class Device:
    """The few calls of CrossPoint's web server the add-on needs."""

    def __init__(self, host: str, timeout: float = 60):
        self.host = host.strip().rstrip("/")
        self.base = "http://" + self.host
        self.timeout = timeout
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
        url = "http://" + self._resolved() + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(url, data=body, method=method)
        if ctype:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise WifiError(f"{method} {path}: {e.code} {e.read().decode('utf-8', 'replace').strip()}") from e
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
        for i in range(0, len(paths), 20):
            self._call("POST", "/delete", body=urllib.parse.urlencode({"paths": json.dumps(paths[i:i + 20])}).encode(),
                       ctype="application/x-www-form-urlencoded")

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
    """SD path ("/anki/cards.bin") -> local path, for everything an export writes."""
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
    if os.path.isfile(os.path.join(root, fmt.LAUNCHER)):
        os.remove(os.path.join(root, fmt.LAUNCHER))


def pull(dev: Device, root: str, progress=lambda _t: None) -> None:
    """Makes the staging folder's /anki match the reader's for what the add-on reads."""
    progress("Listing the reader's Anki folder...")
    os.makedirs(root, exist_ok=True)
    local_dir = os.path.join(root, fmt.SD_DIR)
    remote = dev.listdir("/" + fmt.SD_DIR)
    if remote is None:  # nothing on the reader yet (or the card was wiped): start clean
        _forget_export(root)
        _save_manifest(root, {})
        return
    files = {n: it for n, it in remote.items() if not it.get("isDirectory")}
    if files and not any(n in files for n in ("export.json", "cards.bin", "reviews.log")):
        raise WifiError(f"The reader's /{fmt.SD_DIR} folder was not written by this add-on. Rename or move it "
                        "first (it is never replaced).")
    manifest = _load_manifest(root)
    local_export = os.path.join(local_dir, "export.json")
    # A send from here that did not finish leaves cards.bin without export.json (it
    # is hidden while the cards are replaced, sent last). The reader cannot study
    # then, so it has nothing new but its logs: keep this export and finish sending it.
    unfinished = "export.json" not in files and "cards.bin" in files and os.path.isfile(local_export)
    same_export = unfinished or "export.json" in files and os.path.isfile(local_export) and \
        dev.download(f"/{fmt.SD_DIR}/export.json") == open(local_export, "rb").read()
    if not same_export:
        # Exported from elsewhere (another computer, a card reader): take the reader's copy as it is.
        # This folder's font and launcher were another export's: dropped, so a sync that keeps the
        # reader's export never sends them (a new export writes its own).
        _forget_export(root)
        manifest = {}
        wanted = list(files)
    else:
        # Only the reader's logs change on the reader.
        wanted = [n for n in files if n.startswith("reviews") and n.endswith(".log")]
    os.makedirs(local_dir, exist_ok=True)
    for name in wanted:
        progress(f"Downloading {name}...")
        data = dev.download(f"/{fmt.SD_DIR}/{name}")
        with open(os.path.join(local_dir, name), "wb") as f:
            f.write(data)
        manifest[f"/{fmt.SD_DIR}/{name}"] = hashlib.sha1(data).hexdigest()
    # A log the reader no longer has (removed by hand) is gone here too.
    log = os.path.join(local_dir, "reviews.log")
    if "reviews.log" not in files and os.path.exists(log):
        os.remove(log)
        manifest.pop(f"/{fmt.SD_DIR}/reviews.log", None)
    _save_manifest(root, manifest)


def push(dev: Device, root: str, progress=lambda _t: None) -> int:
    """Sends changed files to the reader and removes files the staging folder no
    longer has. Returns the number of files sent."""
    manifest = _load_manifest(root)
    local = _local_files(root)
    want = {sd: _sha1(p) for sd, p in local.items()}
    changed = [sd for sd, h in want.items() if manifest.get(sd) != h]
    anki = "/" + fmt.SD_DIR
    font_prefix = f"/.fonts/{fontgen.FAMILY}/"
    export_changed = f"{anki}/export.json" in changed

    # The reader lists a missing folder as empty: create it either way.
    dev.mkdir("/", fmt.SD_DIR)
    remote_anki = dev.listdir(anki) or {}
    remote_media = dev.listdir(anki + "/media") or {}
    if any(sd.startswith(anki + "/media/") for sd in want):
        dev.mkdir(anki, "media")
    # Files missing on the reader are sent again even when the manifest has them.
    for sd in want:
        name = sd.rsplit("/", 1)[1]
        remote = remote_media if sd.startswith(anki + "/media/") else remote_anki if sd.startswith(anki + "/") else None
        if remote is not None and name not in remote and sd not in changed:
            changed.append(sd)

    font_files = [sd for sd in want if sd.startswith(font_prefix)]
    if any(sd in changed for sd in font_files):
        dev.delete_font(fontgen.FAMILY)  # the set of sizes may have changed
        changed = [sd for sd in changed if not sd.startswith(font_prefix)] + font_files
    # The reader reads export.json, cards.bin and text.bin together. Images and
    # fonts go first (an export only adds images, under new names); then the old
    # export is hidden while these three are replaced, export.json last, so an
    # interrupted transfer leaves the reader without decks for as short a time as possible.
    together = [f"{anki}/cards.bin", f"{anki}/text.bin", f"{anki}/export.json"]
    changed.sort(key=lambda sd: (together.index(sd) if sd in together else -1, sd))
    hide_at = next((i for i, sd in enumerate(changed) if sd in together), len(changed))
    for i, sd in enumerate(changed):
        if i == hide_at and export_changed and "export.json" in remote_anki:
            dev.delete([f"{anki}/export.json"])
        progress(f"Uploading changed files... {i + 1}/{len(changed)}")
        folder, name = sd.rsplit("/", 1)
        with open(local[sd], "rb") as f:
            data = f.read()
        if sd.startswith(font_prefix):
            dev.upload_font(fontgen.FAMILY, name, data)
        else:
            dev.upload(folder or "/", name, data)
        manifest[sd] = want[sd]
        _save_manifest(root, manifest)

    # Remove what the staging folder dropped. A new export replaces the whole
    # folder, as on a card reader (the reader's state.json goes too). Otherwise
    # (a merge) only files that came from here go: reviews.log, renamed to
    # reviews.merged-* by the merge.
    progress("Removing files the new export no longer has...")
    pngs = {sd.rsplit("/", 1)[1][:-4] for sd in want if sd.endswith(".png")}

    def drop(sd: str) -> bool:
        if sd in want:
            return False
        if sd == f"{anki}/reviews.log":
            return sd in manifest  # never read here: the reader's own reviews, keep them
        return export_changed or sd in manifest

    gone = [f"{anki}/{n}" for n, it in remote_anki.items() if not it.get("isDirectory") and drop(f"{anki}/{n}")]
    for name, it in remote_media.items():
        keep = name.endswith(".pxc") and name[:-4] in pngs  # the reader's cache of a kept image
        if not it.get("isDirectory") and not keep and drop(f"{anki}/media/{name}"):
            gone.append(f"{anki}/media/{name}")
    if gone:
        dev.delete(gone)
    _save_manifest(root, {sd: h for sd, h in manifest.items() if sd in want})
    return len(changed)
