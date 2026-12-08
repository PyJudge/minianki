"""SD-card format shared by export and merge (see docs/DESIGN.md).

Presets are written to export.json once; the reader and the PC replay both
build their AkConfig from that JSON, so they schedule with identical inputs.
"""

from __future__ import annotations

import ctypes as C
import json
import os
import re
import secrets
import struct
import time
from datetime import datetime, timedelta
from datetime import time as dtime

from .akffi import AkCard, AkConfig, AkDayCutoff

FORMAT_VERSION = 5  # 2: text.bin also holds the answer without the question; 3: card mtime and template;
# 4: export.json roots/excluded (the decks the reader keeps) and deck ids; X log lines (deck deleted on the reader);
# 5: a folder per deck (decks/<deck id>/cards.bin, text.bin and its images), today's data in state.json only
READABLE_VERSIONS = (3, 4, 5)  # a 3 or 4 is read for merging its log and to carry its decks over
# The readers this add-on syncs (the user picks one; its id goes to export.json
# "device"). The SD format and the merge are the same for all; only these differ.
# status: what /api/status "device" says (the X3/X4 firmware: "X3"/"X4"; S3 boards:
# their board name). width: card text width in px, as the reader lays cards out
# (measured in the simulators); wide images are made this wide. usb: the reader
# offers its SD card as a USB drive.
DEVICES = {
    "x3": {"label": "X3", "status": "X3", "width": 482, "usb": False},
    "x4": {"label": "X4", "status": "X4", "width": 434, "usb": False},
    "x4c": {"label": "X4C", "status": "xteink_x4_classic", "width": 426, "usb": True},
    "x4pro": {"label": "X4 Pro", "status": "xteink_x4_pro", "width": 434, "usb": True},
}
DEFAULT_DEVICE = "x4pro"  # cards written before the setting existed say "x4pro"


def device_label(device: str) -> str:
    return DEVICES[device]["label"]


def device_from_status(name: str) -> str | None:
    """The device id of a reader's /api/status "device"; None for any other reader."""
    return next((d for d, v in DEVICES.items() if v["status"].lower() == name.lower()), None)


MENU_NAME = "miniAnki"
SD_DIR = "anki"
DECKS_DIR = "decks"  # under SD_DIR: one folder per deck with cards, named by the deck id
LAUNCHER = "Anki.x3anki"
WIFI_MANIFEST = "wifi-manifest.json"  # beside the SD files of a Wi-Fi copy (wifi.py): the files sent, with their hashes
# Under SD_DIR: the reader's firmware version, written by the reader when its Anki screen
# opens (also when it cannot read the decks there): kept through every export.
FIRMWARE_FILE = "firmware.txt"


class Cancelled(Exception):
    """The user cancelled a long step (converting, sending). What was done so far is kept
    where the next sync can go on from it; nothing half-made is left in use."""


def addon_version() -> str:
    """This add-on's version (manifest.json "human_version", the repository's VERSION)."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "manifest.json"), encoding="utf-8") as f:
        return json.load(f)["human_version"]


_RE_FIRMWARE = re.compile(r"minianki(\d+)\.(\d+)\.(\d+)")


def firmware_problem(version: str | None) -> str | None:
    """Why a reader whose firmware reports `version` (/api/status "version", or state.json
    "fw": "<CrossPoint>-minianki<x.y.z>-<commit>") cannot be synced by this add-on; None
    when it can. Rule: the same major.minor as the add-on (the file layout changes with
    a minor version; firmware and add-on are released together)."""
    mine = addon_version()
    m = _RE_FIRMWARE.search(version or "")
    if not m:
        return (f"The reader does not run the miniAnki firmware (it reports version {version or 'unknown'}). "
                f"Install miniAnki {mine} on it first (Settings > System > SD Card Firmware Update).")
    theirs = tuple(map(int, m.groups()))
    want = tuple(map(int, mine.split(".")[:2]))
    if theirs[:2] == want:
        return None
    name = ".".join(map(str, theirs))
    if theirs[:2] < want:
        return (f"The reader runs miniAnki firmware {name}, which cannot read the decks this add-on ({mine}) "
                f"writes. Update the reader's firmware to {mine} first (Settings > System > SD Card Firmware "
                "Update), then sync again. Its reviews stay on the reader until then.")
    return (f"The reader runs miniAnki firmware {name}, newer than this add-on ({mine}). Update the add-on, "
            "then sync again.")
# note id, deck index, flags, text offset, card mtime (s), template index, padding
RECORD_TAIL = struct.Struct("<qHHIIHH")
RECORD_SIZE = C.sizeof(AkCard) + RECORD_TAIL.size
FLAG_MARKED = 1  # record flags: the card has an Anki flag
FLAG_DELETED = 2  # set by the reader only (its note deleted there); never exported
assert RECORD_SIZE == 96

# A random id kept in the collection's config (synced by AnkiWeb with it) and
# written to export.json: a merge refuses a reader exported from another collection.
COLLECTION_ID_KEY = "x3anki_collection_id"


def collection_id(col, create: bool = False) -> str | None:
    cid = col.get_config(COLLECTION_ID_KEY, None)
    if not cid and create:
        cid = secrets.token_hex(8)
        col.set_config(COLLECTION_ID_KEY, cid)
    return cid


def preset_json(col, conf: dict) -> dict:
    """Deck options -> the preset object of export.json."""
    from anki.config import Config

    new, lapse, rev = conf["new"], conf["lapse"], conf["rev"]
    params = conf.get("fsrsParams6") or conf.get("fsrsParams5") or conf.get("fsrsWeights") or []
    return {
        "learn": list(new["delays"]),
        "relearn": list(lapse["delays"]),
        "fsrs_params": list(params),
        "fsrs": bool(col.get_config("fsrs", False)),
        "short_term_with_steps": bool(col.get_config_bool(Config.Bool.FSRS_SHORT_TERM_WITH_STEPS_ENABLED)),
        "leech_suspend": lapse["leechAction"] == 0,
        "grad_good": new["ints"][0],
        "grad_easy": new["ints"][1],
        "max_ivl": rev["maxIvl"],
        "leech_threshold": lapse["leechFails"],
        "min_lapse_ivl": lapse["minInt"],
        "cap_secs": conf["maxTaken"],
        "initial_ease": new["initialFactor"] / 1000.0,
        "hard_mult": rev["hardFactor"],
        "easy_mult": rev["ease4"],
        "ivl_mult": rev["ivlFct"],
        "lapse_mult": lapse["mult"],
        "desired_retention": conf["desiredRetention"],
        "new_per_day": new["perDay"],
        "rev_per_day": rev["perDay"],
        "bury_new": bool(new.get("bury", False)),
        "bury_rev": bool(rev.get("bury", False)),
        "bury_interday": bool(conf.get("buryInterdayLearning", False)),
        # Display order: 0 mix, 1 after reviews, 2 before reviews (Anki's ReviewMix).
        "new_mix": int(conf.get("newMix", 0)),
        "interday_mix": int(conf.get("interdayLearningMix", 0)),
    }


def deck_preset_json(col, deck: dict) -> dict:
    """The preset object a deck's cards are scheduled with: its deck options, with the
    deck's own desired retention ("This deck", stored in percent) when it has one, as
    Anki answers with home_deck.effective_desired_retention (rslib decks/mod.rs)."""
    p = preset_json(col, col.decks.config_dict_for_deck_id(deck["id"]))
    own = deck.get("desiredRetention")
    if isinstance(own, (int, float)) and not isinstance(own, bool):
        p["desired_retention"] = own / 100.0
    return p


# AkConfig field <- export.json preset key
_CONFIG_FIELDS = {
    "fsrs_enabled": "fsrs", "fsrs_short_term_with_steps": "short_term_with_steps", "leech_suspend": "leech_suspend",
    "graduating_interval_good": "grad_good", "graduating_interval_easy": "grad_easy",
    "maximum_review_interval": "max_ivl", "leech_threshold": "leech_threshold",
    "minimum_lapse_interval": "min_lapse_ivl", "cap_answer_time_to_secs": "cap_secs",
    "initial_ease": "initial_ease", "hard_multiplier": "hard_mult", "easy_multiplier": "easy_mult",
    "interval_multiplier": "ivl_mult", "lapse_multiplier": "lapse_mult", "desired_retention": "desired_retention",
}


def akconfig(p: dict) -> AkConfig:
    """export.json preset -> AkConfig, as AnkiStore.cpp parsePreset() does."""
    c = AkConfig()
    for name, arr, cnt in (("learn", c.learn_steps, "n_learn_steps"), ("relearn", c.relearn_steps, "n_relearn_steps"),
                           ("fsrs_params", c.fsrs_params, "n_fsrs_params")):
        vals = p[name][: len(arr)]
        arr[: len(vals)] = vals
        setattr(c, cnt, len(vals))
    for field, key in _CONFIG_FIELDS.items():
        setattr(c, field, p[key])
    return c


def cutoff_json(col) -> dict:
    roll = col.get_config("rollover", None)
    return {
        "crt": col.crt,
        "creation_mins_west": col.get_config("creationOffset", None),
        # Anki stores 4 the first time a v2/v3 collection needs a missing rollover.
        "rollover": 4 if roll is None else roll,
    }


def akcutoff(j: dict) -> AkDayCutoff:
    d = AkDayCutoff()
    d.creation_secs = j["crt"]
    d.has_creation_mins_west = j["creation_mins_west"] is not None
    d.creation_mins_west = j["creation_mins_west"] or 0
    d.has_rollover_hour = j["rollover"] is not None
    d.rollover_hour = j["rollover"] or 0
    return d


# AkCard field <-> anki Card attribute, for the scheduling columns.
_CARD_FIELDS = {"ctype": "type", "queue": "queue", "due": "due", "interval": "ivl", "ease_factor": "factor",
                "reps": "reps", "lapses": "lapses", "remaining_steps": "left"}
# Optional values, each with its has_<name> flag (same name on the anki Card).
OPTIONAL_FIELDS = ("original_position", "desired_retention", "decay", "last_review_time")


def set_optional(a: AkCard, name: str, value) -> None:
    """Sets an optional AkCard value and its has_ flag; None leaves it unset."""
    if value is not None:
        setattr(a, "has_" + name, 1)
        setattr(a, name, value)


def akcard_from_card(card) -> AkCard:
    a = AkCard()
    a.id = card.id
    for field, attr in _CARD_FIELDS.items():
        setattr(a, field, getattr(card, attr))
    if card.memory_state is not None:
        a.has_memory_state = 1
        a.stability = card.memory_state.stability
        a.difficulty = card.memory_state.difficulty
    for name in OPTIONAL_FIELDS:
        set_optional(a, name, getattr(card, name))
    return a


def apply_akcard_to_card(a: AkCard, card) -> None:
    """Writes the scheduling columns of `a` into an anki Card (not saved)."""
    from anki.cards import FSRSMemoryState

    for field, attr in _CARD_FIELDS.items():
        setattr(card, attr, getattr(a, field))
    card.memory_state = (
        FSRSMemoryState(stability=a.stability, difficulty=a.difficulty) if a.has_memory_state else None
    )
    for name in OPTIONAL_FIELDS:
        setattr(card, name, getattr(a, name) if getattr(a, "has_" + name) else None)


def restored_queue(a: AkCard) -> int:
    """The queue of a buried card (-2, -3) once it is unburied, as Anki restores it at the
    day rollover (rslib scheduler/filtered/card.rs restore_queue_from_type) and the reader
    does (AnkiStore.cpp restoreBuried); any other card's queue as it is."""
    if a.queue not in (-2, -3):
        return a.queue
    if a.ctype in (1, 3):  # learning, relearning: intraday when due is a time
        return 1 if a.due > 1_000_000_000 else 3
    return 0 if a.ctype == 0 else 2


_EXACT = ("ctype", "due", "interval", "ease_factor", "reps", "lapses", "remaining_steps", "has_original_position",
          "has_memory_state", "has_desired_retention", "has_decay", "has_last_review_time")
_VALUES = (("original_position", "has_original_position", False), ("last_review_time", "has_last_review_time", False),
           ("stability", "has_memory_state", True), ("difficulty", "has_memory_state", True),
           ("desired_retention", "has_desired_retention", True), ("decay", "has_decay", True))


def same_schedule(a: AkCard, b: AkCard) -> bool:
    """The two cards hold the same schedule. Burying is left out (the queues are compared
    unburied); decimals may differ by a rounding (the reader's log keeps 2 to 4 places)."""
    if any(getattr(a, f) != getattr(b, f) for f in _EXACT) or restored_queue(a) != restored_queue(b):
        return False
    for name, has, decimal in _VALUES:
        if getattr(a, has):
            x, y = getattr(a, name), getattr(b, name)
            if (abs(x - y) > 2e-4 + 1e-6 * abs(x)) if decimal else x != y:
                return False
    return True


def rollover_hour(col) -> int:
    roll = col.get_config("rollover", None)
    return 4 if roll is None else roll  # as cutoff_json


def local_day(t: float, rollover: int):
    """The date of Anki's day that holds the time `t`: a day starts at the rollover hour
    of this computer's local time. By the calendar, not by 86,400 seconds: the day the
    clocks change is 23 or 25 hours long."""
    return (datetime.fromtimestamp(t) - timedelta(hours=rollover)).date()


def day_start_secs(col, now: float | None = None) -> int:
    """When Anki's day of `now` (default: this moment) began."""
    rollover = rollover_hour(col)
    day = local_day(time.time() if now is None else now, rollover)
    return int(datetime.combine(day, dtime(rollover)).timestamp())


def last_review_secs(col, cid: int) -> int | None:
    # rslib storage/revlog/time_of_last_review.sql
    v = col.db.scalar(
        "select id / 1000 from revlog where cid = ? and ease between 1 and 4 and (type != 3 or factor != 0) "
        "order by id desc limit 1",
        cid,
    )
    return int(v) if v is not None else None


def reader_card(col, card) -> tuple[AkCard, bool]:
    """The card as the reader gets it: Anki's card, with the FSRS memory state computed
    when it is missing and the last review time taken from the history when the card has
    none (the reader needs both to schedule). Also whether the memory state was computed.

    The memory state is the one Anki itself would answer the card with (rslib scheduler/
    answering/mod.rs card_state_updater): from the review history, else from the card's
    interval and ease, else none (no history and no interval: FSRS starts it as new,
    and so does the reader)."""
    from anki.cards import FSRSMemoryState

    computed = False
    if card.type != 0:
        if card.memory_state is None and col.get_config("fsrs", False):
            ms = col.compute_memory_state(card.id)
            if ms.stability is None and card.ivl > 0:
                ms = _inferred_memory_state(col, card.id)  # no history: from the interval and ease
            if ms is not None and ms.stability is not None:
                card.memory_state = FSRSMemoryState(stability=ms.stability, difficulty=ms.difficulty)
                computed = True
        if card.last_review_time is None:
            card.last_review_time = last_review_secs(col, card.id)
    return akcard_from_card(card), computed


def _inferred_memory_state(col, cid: int):
    """The memory state in the card's current scheduling state, as Anki works it out
    before an answer (for a card without review history: fsrs memory_state_from_sm2 of
    its interval, ease and the deck options' historical retention). None when it has none."""
    try:
        now = col._backend.get_scheduling_states(cid).current.normal
    except Exception:  # noqa: BLE001 — a card Anki cannot schedule: exported without the state
        return None
    kind = now.WhichOneof("kind")
    state = now.review if kind == "review" else now.relearning.review if kind == "relearning" else \
        now.learning if kind == "learning" else None
    return state.memory_state if state is not None and state.HasField("memory_state") else None


def akcard_bytes(a: AkCard) -> bytes:
    return bytes(a)


def akcard_from_bytes(b: bytes) -> AkCard:
    return AkCard.from_buffer_copy(b[: C.sizeof(AkCard)])


def record_bytes(a: AkCard, note_id: int, deck: int, text_offset: int, flags: int = 0, mtime: int = 0,
                 template: int = 0) -> bytes:
    return bytes(a) + RECORD_TAIL.pack(note_id, deck, flags, text_offset, mtime, template, 0)
