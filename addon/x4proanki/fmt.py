"""SD-card format shared by export and merge (see docs/DESIGN.md).

Presets are written to export.json once; the reader and the PC replay both
build their AkConfig from that JSON, so they schedule with identical inputs.
"""

from __future__ import annotations

import ctypes as C
import secrets
import struct

from .akffi import AkCard, AkConfig, AkDayCutoff

FORMAT_VERSION = 4  # 2: text.bin also holds the answer without the question; 3: card mtime and template;
# 4: export.json roots/excluded (the decks the reader keeps) and deck ids; X log lines (deck deleted on the reader)
READABLE_VERSIONS = (3, 4)  # a 3 is read for merging and to carry its decks over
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
LAUNCHER = "Anki.x3anki"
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


def akcard_bytes(a: AkCard) -> bytes:
    return bytes(a)


def akcard_from_bytes(b: bytes) -> AkCard:
    return AkCard.from_buffer_copy(b[: C.sizeof(AkCard)])


def record_bytes(a: AkCard, note_id: int, deck: int, text_offset: int, flags: int = 0, mtime: int = 0,
                 template: int = 0) -> bytes:
    return bytes(a) + RECORD_TAIL.pack(note_id, deck, flags, text_offset, mtime, template, 0)
