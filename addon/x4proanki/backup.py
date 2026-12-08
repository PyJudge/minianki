"""Backups the add-on makes (docs/DESIGN.md section 6).

Collection: Anki's own backup, made just before a merge first writes, kept in the
folder "miniAnki" inside the profile's backup folder (KEEP_BACKUPS newest).

Reader: before a sync replaces the export on a reader, the export as it is there
(/anki, the launcher, the card font) is copied to
user_files/<profile>/reader-backups/<time>-<export id>/ with this computer's
state of it; restore() writes one back. A file that an earlier backup already
holds (same place, size and time; an image: same name and size) is linked, not
copied, so backups of a large deck share its images.
"""

from __future__ import annotations

import json
import os
import shutil
import time

from . import fmt, fontgen, readerstate

KEEP_BACKUPS = 30  # config "keep_backups": collection backups made before merging
KEEP_READER_BACKUPS = 10  # config "keep_reader_backups"
_PARTS = (fmt.SD_DIR, os.path.join(".fonts", fontgen.FAMILY))  # with the launcher: an export on a card
_INFO, _STATE = "backup.json", "reader-state.json"


def collection_backup_folder(anki_backup_folder: str) -> str:
    return os.path.join(anki_backup_folder, fmt.MENU_NAME)


def prune_collection_backups(folder: str, keep: int = KEEP_BACKUPS) -> list[str]:
    """Keeps the `keep` newest of the collection backups this add-on made."""
    return readerstate.keep_latest(folder, keep, lambda n: n.endswith(".colpkg"))


class RestoreError(Exception):
    """The backup cannot be put back there; nothing was changed."""


def _folder(state_dir: str) -> str:
    return os.path.join(state_dir, "reader-backups")


def _files(root: str) -> list[str]:
    """The files of the export under `root`, relative to it (not the log: it is merged)."""
    out = [fmt.LAUNCHER] if os.path.isfile(os.path.join(root, fmt.LAUNCHER)) else []
    for part in _PARTS:
        for dirpath, _dirs, names in os.walk(os.path.join(root, part)):
            out += [os.path.relpath(os.path.join(dirpath, n), root) for n in names
                    if not n.startswith("reviews") and not n.endswith((".new", ".tmp")) and n != fmt.FIRMWARE_FILE]
    return out


def _whole(root: str) -> dict | None:
    """The export under `root` when every deck with cards has its files there (a
    Wi-Fi copy can lack them: decks sent from another computer), else None."""
    try:
        export = readerstate.reader_export(root)
    except ValueError:
        return None
    if not export or export.get("version") != fmt.FORMAT_VERSION:
        return None
    decks = os.path.join(root, fmt.SD_DIR, fmt.DECKS_DIR)
    ok = all(os.path.isfile(os.path.join(decks, str(d["id"]), name))
             for d in export.get("decks", []) if d.get("count") for name in ("cards.bin", "text.bin"))
    return export if ok else None


def save_reader(root: str, state_dir: str, keep: int = KEEP_READER_BACKUPS) -> str | None:
    """Backs up the export under `root` (an SD card folder, or the Wi-Fi copy of what
    the reader has). One backup per export; returns its folder, or None when there
    is no whole export to keep (or `keep` is 0: no backups are made)."""
    export = _whole(root) if keep > 0 else None
    if export is None:
        return None
    folder = _folder(state_dir)
    os.makedirs(folder, exist_ok=True)
    have = sorted(n for n in os.listdir(folder) if os.path.isfile(os.path.join(folder, n, _INFO)))
    same = next((n for n in have if n.endswith("-" + export["export_id"])), None)
    if same:
        return os.path.join(folder, same)
    # Files are shared with the latest backup of the same reader model (another model's
    # images have other sizes and names).
    previous = next((b["path"] for b in reader_backups(state_dir) if b.get("device") == export.get("device")), None)
    name = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + export["export_id"]
    tmp = os.path.join(folder, name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    for rel in _files(root):
        src, dst = os.path.join(root, rel), os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        old = os.path.join(previous, rel) if previous else None
        # Only files the reader never writes are linked: images (one name, one content) and
        # text or font files of the same size and time. Cards and state are always copied.
        if old and os.path.isfile(old) and os.path.getsize(old) == os.path.getsize(src) and (
                rel.endswith((".png", ".pxc")) or (rel.endswith(("text.bin", ".cpfont")) and int(
                    os.path.getmtime(old)) == int(os.path.getmtime(src)))):
            try:
                os.link(old, dst)
                continue
            except OSError:
                pass  # a file system without links: copy
        shutil.copy2(src, dst)
    st = readerstate.load(state_dir, export["export_id"])
    if st is not None:
        with open(os.path.join(tmp, _STATE), "w", encoding="utf-8") as f:
            json.dump(st, f)
    names = [d["name"] for d in export.get("decks", [])]
    with open(os.path.join(tmp, _INFO), "w", encoding="utf-8") as f:
        json.dump({"export_id": export["export_id"], "saved_at": int(time.time()), "device": export.get("device"),
                   "collection": export.get("collection"),
                   "decks": [n for n in names if not any(n.startswith(o + "::") for o in names)],
                   "cards": sum(d.get("count", 0) for d in export.get("decks", []))}, f)
    os.rename(tmp, os.path.join(folder, name))  # whole, or not there
    readerstate.keep_latest(folder, keep)
    return os.path.join(folder, name)


def reader_backups(state_dir: str) -> list[dict]:
    """The reader backups kept, newest first: {path, export_id, saved_at, device, decks, cards}."""
    folder = _folder(state_dir)
    out = []
    for name in sorted(os.listdir(folder) if os.path.isdir(folder) else [], reverse=True):
        try:
            with open(os.path.join(folder, name, _INFO), encoding="utf-8") as f:
                out.append({**json.load(f), "path": os.path.join(folder, name)})
        except (OSError, ValueError):
            continue  # not finished, or not a backup
    return out


def restore(backup: str, root: str, state_dir: str) -> dict:
    """Writes the export of a backup over the one under `root` (an SD card folder, or
    the Wi-Fi copy that the push then sends), in the order of every export:
    export.json goes first and comes back last. Then this computer's state of that
    export is set to the cards as restored, so the next sync compares with what the
    reader really has. Returns the backup's export.json."""
    with open(os.path.join(backup, fmt.SD_DIR, "export.json"), encoding="utf-8") as f:
        export = json.load(f)
    anki = os.path.join(root, fmt.SD_DIR)
    # Before anything is removed: the folder must be the add-on's (or have no /anki yet),
    # and what is there must not be another reader model's.
    if readerstate.foreign(root):
        raise RestoreError(f"{anki} is a folder that this add-on did not write. Choose the top folder of the "
                           "reader's SD card instead.")
    try:
        there = (readerstate.reader_export(root) or {}).get("device")
    except ValueError:
        there = None
    if there in fmt.DEVICES and there != export.get("device"):
        raise RestoreError(f"The SD card was written for an {fmt.device_label(there)}, the backup is of an "
                           f"{fmt.device_label(export.get('device', fmt.DEFAULT_DEVICE))}.")
    # The reader's own file (its firmware version) stays as the reader wrote it.
    fw_path = os.path.join(anki, fmt.FIRMWARE_FILE)
    firmware = open(fw_path, "rb").read() if os.path.isfile(fw_path) else None
    if os.path.exists(os.path.join(anki, "export.json")):
        os.remove(os.path.join(anki, "export.json"))
    for part in _PARTS:
        shutil.rmtree(os.path.join(root, part), ignore_errors=True)
        shutil.rmtree(os.path.join(root, part) + ".new", ignore_errors=True)
    for rel in _files(backup):
        if rel not in (os.path.join(fmt.SD_DIR, "export.json"), os.path.join(fmt.SD_DIR, fmt.FIRMWARE_FILE)):
            os.makedirs(os.path.dirname(os.path.join(root, rel)) or root, exist_ok=True)
            shutil.copy2(os.path.join(backup, rel), os.path.join(root, rel))
    st = readerstate.read_json(os.path.join(backup, _STATE))
    if st is not None:
        _state_as_restored(st, anki)
        readerstate.save(state_dir, st)
    os.makedirs(anki, exist_ok=True)
    if firmware is not None:
        with open(fw_path, "wb") as f:
            f.write(firmware)
    shutil.copy2(os.path.join(backup, fmt.SD_DIR, "export.json"), os.path.join(anki, "export.json"))
    return export


def _state_as_restored(st: dict, anki: str) -> None:
    """Sets the state's cards to the restored cards.bin files (the backup of a Wi-Fi
    copy holds the cards as exported, the state as last synced) and today's
    state to the restored state.json."""
    cards = st["cards"]
    for did, rec in st["decks"].items():
        with open(os.path.join(anki, fmt.DECKS_DIR, did, "cards.bin"), "rb") as f:
            raw = f.read()
        for i, cid in enumerate(rec["cards"]):
            r = raw[i * fmt.RECORD_SIZE:(i + 1) * fmt.RECORD_SIZE]
            if len(r) < fmt.RECORD_SIZE:
                break
            nid, _deck, flags = fmt.RECORD_TAIL.unpack(r[-fmt.RECORD_TAIL.size:])[:3]
            if flags & fmt.FLAG_DELETED:  # its note was deleted on the reader
                cards.pop(str(cid), None)
            else:
                was = cards.get(str(cid), {})
                colour = (was.get("flag") or 1) if flags & fmt.FLAG_MARKED else 0  # on: the colour it had
                cards[str(cid)] = {**was, **readerstate.new_card(fmt.akcard_from_bytes(r), nid, int(did), colour)}
    st["today"] = readerstate.reader_today(os.path.dirname(anki), st["export"]["export_id"])
