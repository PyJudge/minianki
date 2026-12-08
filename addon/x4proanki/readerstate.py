"""What this computer keeps about a reader (docs/DESIGN.md section 6).

states/<export id>.json   the reader's state at the last sync: its export.json, the
                          cards of every deck (schedule, flag, note, deck) as they
                          are on the reader, today's state.json, and what the export
                          was made from (per deck: a hash of the sources, the images,
                          the characters). One file per export, rewritten by every
                          sync; never a history to replay.
logs/<time>-<collection>-<export id>-<hash>.log
                          the reader's reviews.log of every sync, as merged (lines
                          that were not merged start with '#').
Both live under user_files/<profile>/, outside the collection: nothing here
goes to AnkiWeb.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time

from . import fmt

KEEP_STATES = 10  # one per reader in use; older ones (replaced or abandoned exports) go
KEEP_LOGS = 30  # config "keep_logs"
BURY_NEW, BURY_REVIEW, BURY_INTERDAY = 1, 2, 4  # AnkiStore.h: the kinds state.json "buried" holds
BURY_KIND = {0: BURY_NEW, 2: BURY_REVIEW, 3: BURY_INTERDAY}


def keep_latest(folder: str, keep: int, match=lambda name: True) -> list[str]:
    """Removes all but the `keep` newest entries of `folder` that `match` (by
    name, which starts with a time, else by modification time). Returns the names removed."""
    try:
        names = [n for n in os.listdir(folder) if match(n)]
    except OSError:
        return []
    names.sort(key=lambda n: (os.path.getmtime(os.path.join(folder, n)), n))
    gone = names[:max(0, len(names) - max(0, keep))]
    for n in gone:
        p = os.path.join(folder, n)
        shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
    return gone


# --- the reader's files -------------------------------------------------------

def read_json(path: str) -> dict | None:
    """The JSON object in `path`; None when the file is missing. ValueError when it is damaged."""
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
    except FileNotFoundError:
        return None
    if not isinstance(v, dict):
        raise ValueError(f"{path} is not a JSON object")
    return v


def reader_export(sd_root: str) -> dict | None:
    """The reader's export.json (None: no export there)."""
    return read_json(os.path.join(sd_root, fmt.SD_DIR, "export.json"))


def reader_today(sd_root: str, export_id: str | None) -> dict:
    """The reader's state.json when it belongs to this export, else {} (the reader
    starts an empty day then, as AnkiStore.cpp loadState does). A damaged file counts
    as none: it only holds today's counts, which the next export writes anew."""
    try:
        v = read_json(os.path.join(sd_root, fmt.SD_DIR, "state.json")) or {}
    except ValueError:
        return {}
    return v if v.get("export_id") == export_id else {}


# --- the state file -----------------------------------------------------------

def _path(state_dir: str, export_id: str) -> str:
    return os.path.join(state_dir, "states", export_id + ".json")


def load(state_dir: str, export_id: str | None) -> dict | None:
    if not export_id:
        return None
    try:
        return read_json(_path(state_dir, export_id))
    except ValueError:
        return None  # damaged: as if this computer had no record


def save(state_dir: str, st: dict) -> None:
    path = _path(state_dir, st["export"]["export_id"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(path + ".tmp", path)
    keep_latest(os.path.dirname(path), KEEP_STATES, lambda n: n.endswith(".json"))


def new_card(ak, nid: int, did: int, flag: int, mod: int | None = None) -> dict:
    """`flag`: Anki's flag colour (1-7), 0 for none. The reader shows any colour as "on".
    `mod`: Anki's modification time of the card as sent (merger._changed_in_anki)."""
    return {"rec": fmt.akcard_bytes(ak).hex(), "nid": nid, "did": did, "flag": int(flag) & 7, "mod": mod}


# What tells the reader's /anki folder from someone's own "anki" folder: any of these in it
# (cards.bin: an export of 1.0.x; sending.json: a Wi-Fi send that did not finish).
OURS = ("export.json", "export.json.new", "state.json", "reviews.log", "sending.json", "cards.bin", fmt.DECKS_DIR,
        fmt.FIRMWARE_FILE)


def ours(anki: str) -> bool:
    """The folder `anki` holds something this add-on or the reader wrote."""
    return any(os.path.exists(os.path.join(anki, f)) for f in OURS)


def foreign(sd_root: str) -> bool:
    """The folder has an /anki that this add-on did not write (someone's own "anki" or
    "Anki" folder): never replaced."""
    anki = os.path.join(sd_root, fmt.SD_DIR)
    return os.path.isdir(anki) and bool(os.listdir(anki)) and not ours(anki)


def record(c: dict):
    return fmt.akcard_from_bytes(bytes.fromhex(c["rec"]))


def apply_log(st: dict, log, today: dict) -> None:
    """The reader's state after its log: each answered card as its last answer left it,
    flags as last set, the cards of deleted notes and decks gone. Applying the same
    log again changes nothing. `today`: the reader's state.json."""
    cards = st["cards"]
    for e in log.answers:
        if str(e.cid) in cards:
            cards[str(e.cid)]["rec"] = fmt.akcard_bytes(e.card).hex()
    for cid, on in {str(fe.cid): fe.marked for fe in log.flags}.items():  # the last one of each card
        if cid in cards:
            cards[cid]["flag"] = (cards[cid]["flag"] or 1) if on else 0  # on: the colour it had, else red
    nids = {de.nid for de in log.deletes}
    gone = deleted_deck_ids(st["export"], log.deleted_decks)
    for cid in [cid for cid, c in cards.items() if c["nid"] in nids or c["did"] in gone]:
        del cards[cid]
    st["today"] = today


def deleted_deck_ids(export: dict, indices: list[int]) -> set[int]:
    """The ids of the decks under the export.json deck indexes deleted on the reader."""
    decks = export.get("decks", [])
    tops = [decks[i]["name"] for i in indices if 0 <= i < len(decks)]
    return {d.get("id") for d in decks if any(d["name"] == t or d["name"].startswith(t + "::") for t in tops)}


class View:
    """The reader's cards as they are now (the state file and today's state.json),
    to compare with Anki's. `today`: Anki's day number now."""

    def __init__(self, st: dict, today: int):
        self.cards = st["cards"]
        self.today = today
        self.deck_day = {d.get("id"): d.get("day", st["export"].get("today", -1)) for d in st["export"].get("decks", [])}
        t = st.get("today") or {}
        # note id * 8 + kinds, as AnkiStore.cpp saveState writes them; a list of an earlier day buries nothing
        self.buried = {v >> 3: v & 7 for v in t.get("buried", [])} if t.get("day") == today else {}

    def hidden(self, c: dict, a) -> bool:
        """The reader hides the card today: exported buried and still that day, or a
        sibling answered there today buried its kind."""
        if a.queue in (-2, -3):
            return self.deck_day.get(c["did"], -1) >= self.today
        return bool(self.buried.get(c["nid"], 0) & BURY_KIND.get(a.queue, 0))

    def same(self, c: dict, anki, anki_flag: int, anki_did: int, burying: bool = True) -> bool:
        """The reader's card `c` and Anki's card (`anki`: fmt.reader_card) are the same:
        schedule, flag on or off, deck, and (`burying`) whether it is hidden today.
        Burying is compared only for a card that could be shown today."""
        a = record(c)
        if not fmt.same_schedule(a, anki) or bool(c["flag"]) != bool(anki_flag) or c["did"] != anki_did:
            return False
        q = fmt.restored_queue(anki)
        shown_today = q in (0, 1) or (q in (2, 3) and anki.due <= self.today)
        return not burying or not shown_today or self.hidden(c, a) == (anki.queue in (-2, -3))


# --- exports of miniAnki 1.0.x ------------------------------------------------

def from_legacy(col, state_dir: str, sd_root: str, export_id: str, parse) -> dict | None:
    """The state of a 1.0.x export (file layout 3 or 4), from the snapshot that version
    kept (exports/<id>.json: the cards as exported) and the merged logs it left on the
    reader (applied in order). None when the snapshot is gone. `parse`: merger.read_log.

    A 1.0.0 snapshot holds only each card's schedule: its note, deck and flag are taken
    from the reader's /anki/cards.bin (the note id, the flag bit and its place among the
    decks of export.json), and for a card that file does not have (or without the file)
    from the collection. The flag in cards.bin is the reader's flag now: for a card whose
    flag the log not merged yet changes, the state gets the flag from before the log's
    first change (the reader toggles a flag). An "on" flag has Anki's colour, else red."""
    try:
        snap = read_json(os.path.join(state_dir, "exports", export_id + ".json"))
    except ValueError:
        snap = None
    if not snap or "cards" not in snap or "export" not in snap:
        return None
    export = snap["export"]
    for d in export.get("decks", []):  # layout 3 names its decks; later ones give their ids
        if "id" not in d:
            d["id"] = col.decks.id_for_name(d.get("name", "")) or 0
    on_reader = _legacy_reader_cards(sd_root, export)
    first_change: dict[int, bool] = {}
    try:
        with open(os.path.join(sd_root, fmt.SD_DIR, "reviews.log"), encoding="utf-8", errors="replace") as f:
            for fe in parse(f.read(), export_id).flags:
                first_change.setdefault(fe.cid, fe.marked)
    except FileNotFoundError:
        pass
    in_anki = {}
    ids = [int(c) for c in snap["cards"]]
    for i in range(0, len(ids), 500):
        for cid, nid, did, flags in col.db.all(
                "select id, nid, case when odid then odid else did end, flags from cards where id in "
                f"({','.join(map(str, ids[i:i + 500]))})"):
            in_anki[cid] = (nid, did, flags & 7)
    cards = {}
    for cid, c in snap["cards"].items():
        if "rec" not in c:
            continue
        nid, did, colour = in_anki.get(int(cid), (0, 0, 0))
        on = bool(c["flag"]) if "flag" in c else bool(colour)  # a 1.0.1 snapshot has the exported flag
        colour = int(c.get("flag") or 0) & 7 or colour
        if int(cid) in on_reader:
            nid, did, on = on_reader[int(cid)]
        if int(cid) in first_change:
            on = not first_change[int(cid)]
        cards[cid] = {"rec": c["rec"], "nid": c.get("nid") or nid, "did": c.get("did") or did,
                      "flag": (colour or 1) if on else 0, "mod": c.get("mod")}
    st = {"export": export, "legacy": True, "decks": {}, "today": {}, "cards": cards}
    for path in legacy_logs(sd_root, f"reviews.merged-{export_id}-"):
        with open(path, encoding="utf-8", errors="replace") as f:
            apply_log(st, parse(f.read(), export_id), {})
    return st


def _legacy_reader_cards(sd_root: str, export: dict) -> dict[int, tuple[int, int, bool]]:
    """Card id -> (note id, deck id, flag on) from a 1.0.x reader's one cards.bin: the
    decks are ranges of it (export.json "first" and "count")."""
    try:
        with open(os.path.join(sd_root, fmt.SD_DIR, "cards.bin"), "rb") as f:
            raw = f.read()
    except OSError:
        return {}
    out = {}
    for d in export.get("decks", []):
        first, count = d.get("first", 0), d.get("count", 0)
        for i in range(first, first + count):
            r = raw[i * fmt.RECORD_SIZE:(i + 1) * fmt.RECORD_SIZE]
            if len(r) < fmt.RECORD_SIZE:
                break
            nid, _deck, flags = fmt.RECORD_TAIL.unpack(r[-fmt.RECORD_TAIL.size:])[:3]
            out[fmt.akcard_from_bytes(r).id] = (nid, d.get("id") or 0, bool(flags & fmt.FLAG_MARKED))
    return out


def legacy_logs(sd_root: str, prefix: str = "reviews.") -> list[str]:
    """The logs 1.0.x left on the reader (reviews.merged-*, reviews.discarded-*), oldest first."""
    d = os.path.join(sd_root, fmt.SD_DIR)
    try:
        names = [n for n in os.listdir(d) if n.startswith(prefix) and n.endswith(".log") and n != "reviews.log"]
    except OSError:
        return []

    def seq(n: str) -> tuple[int, str]:
        tail = n[:-4].rsplit("-", 1)[-1]
        return (int(tail) if tail.isdigit() else 0, n)

    return [os.path.join(d, n) for n in sorted(names, key=seq)]


def move_legacy_logs(sd_root: str, state_dir: str, export_id: str | None) -> int:
    """Moves the logs 1.0.x left on the reader to this computer's logs folder (kept for
    the record under their own names; the roll-back check does not read them), and
    drops that version's snapshot of the export (exports/<id>.json: read by from_legacy)."""
    paths = legacy_logs(sd_root)
    if paths:
        os.makedirs(os.path.join(state_dir, "logs"), exist_ok=True)
    for p in paths:
        shutil.move(p, os.path.join(state_dir, "logs", "legacy-" + os.path.basename(p)))
    snapshots = os.path.join(state_dir, "exports")
    if export_id and os.path.exists(os.path.join(snapshots, export_id + ".json")):
        os.remove(os.path.join(snapshots, export_id + ".json"))
    keep_latest(snapshots, KEEP_STATES)  # other readers not synced since 1.0.x
    return len(paths)


# --- merged logs --------------------------------------------------------------

def archive_log(state_dir: str, collection: str | None, export_id: str, text: str, keep: int = KEEP_LOGS,
                kind: str = "") -> str | None:
    """Keeps a merged log on this computer and drops all but the `keep` newest. The
    same log kept twice (a sync that stopped before the reader's copy was removed)
    is one file. `kind`: "discarded-" for a log that was not merged."""
    if not text.strip() or keep <= 0:
        return None
    folder = os.path.join(state_dir, "logs")
    os.makedirs(folder, exist_ok=True)
    tail = f"-{collection or 'none'}-{export_id or 'none'}-{hashlib.sha1(text.encode()).hexdigest()[:8]}.log"
    have = next((n for n in os.listdir(folder) if n.endswith(tail) or n.endswith(tail[:-4] + ".declined.log")), None)
    if have:
        return os.path.join(folder, have)
    path = os.path.join(folder, kind + time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + tail)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    keep_latest(folder, keep)
    return path


def merged_logs(state_dir: str, collection: str | None) -> list[str]:
    """The logs merged into this collection that are kept here, oldest first (not the
    declined, discarded or 1.0.x ones)."""
    folder = os.path.join(state_dir, "logs")
    try:
        names = sorted(n for n in os.listdir(folder)
                       if n[:1].isdigit() and n.endswith(".log") and not n.endswith(".declined.log")
                       and f"-{collection or 'none'}-" in n)
    except OSError:
        return []
    return [os.path.join(folder, n) for n in names]


def decline(paths: list[str]) -> None:
    """The user chose not to add these logs' missing reviews again: not asked about again."""
    for p in paths:
        if os.path.exists(p):
            os.replace(p, p[:-4] + ".declined.log")
