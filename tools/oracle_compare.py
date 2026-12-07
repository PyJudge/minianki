"""Compare ankicore (Rust, via tools/hostlib) with Anki's own engine.

For random card states and every rating, the card is answered by Anki
(col.sched.answer_card) and by ankicore with the same inputs; all scheduling
columns of the card and the new revlog row must match.

Run with a Python that has `anki` of the target version:
    python tools/oracle_compare.py --n 300
"""

from __future__ import annotations

import argparse
import ctypes as C
import os
import random
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE / "hostlib" / "target" / "release" / "libankicore_host.dylib"

MAX_STEPS = 16


class AkCard(C.Structure):
    _fields_ = [
        ("id", C.c_int64), ("last_review_time", C.c_int64), ("due", C.c_int32),
        ("interval", C.c_uint32), ("reps", C.c_uint32), ("lapses", C.c_uint32),
        ("remaining_steps", C.c_uint32), ("original_position", C.c_uint32),
        ("stability", C.c_float), ("difficulty", C.c_float),
        ("desired_retention", C.c_float), ("decay", C.c_float),
        ("ease_factor", C.c_uint16), ("ctype", C.c_uint8), ("queue", C.c_int8),
        ("has_original_position", C.c_uint8), ("has_memory_state", C.c_uint8),
        ("has_desired_retention", C.c_uint8), ("has_decay", C.c_uint8),
        ("has_last_review_time", C.c_uint8),
    ]


class AkConfig(C.Structure):
    _fields_ = [
        ("learn_steps", C.c_float * MAX_STEPS), ("relearn_steps", C.c_float * MAX_STEPS),
        ("fsrs_params", C.c_float * 21), ("n_learn_steps", C.c_uint8),
        ("n_relearn_steps", C.c_uint8), ("n_fsrs_params", C.c_uint8),
        ("fsrs_enabled", C.c_uint8), ("fsrs_short_term_with_steps", C.c_uint8),
        ("leech_suspend", C.c_uint8), ("graduating_interval_good", C.c_uint32),
        ("graduating_interval_easy", C.c_uint32), ("maximum_review_interval", C.c_uint32),
        ("leech_threshold", C.c_uint32), ("minimum_lapse_interval", C.c_uint32),
        ("cap_answer_time_to_secs", C.c_uint32), ("initial_ease", C.c_float),
        ("hard_multiplier", C.c_float), ("easy_multiplier", C.c_float),
        ("interval_multiplier", C.c_float), ("lapse_multiplier", C.c_float),
        ("desired_retention", C.c_float),
    ]


class AkDayCutoff(C.Structure):
    _fields_ = [
        ("creation_secs", C.c_int64), ("creation_mins_west", C.c_int32),
        ("has_creation_mins_west", C.c_uint8), ("rollover_hour", C.c_uint8),
        ("has_rollover_hour", C.c_uint8),
    ]


class AkTiming(C.Structure):
    _fields_ = [("now", C.c_int64), ("next_day_at", C.c_int64), ("days_elapsed", C.c_uint32)]


class AkRevlog(C.Structure):
    _fields_ = [
        ("id", C.c_int64), ("cid", C.c_int64), ("interval", C.c_int32),
        ("last_interval", C.c_int32), ("ease_factor", C.c_uint32),
        ("taken_millis", C.c_uint32), ("button_chosen", C.c_uint8),
        ("review_kind", C.c_uint8), ("leeched", C.c_uint8),
    ]


def load_lib():
    lib = C.CDLL(str(LIB))
    lib.h_timing.argtypes = [C.POINTER(AkDayCutoff), C.c_int64, C.c_int32, C.POINTER(AkTiming)]
    lib.h_answer.argtypes = [C.POINTER(AkCard), C.POINTER(AkConfig), C.POINTER(AkTiming), C.c_uint8,
                             C.c_int64, C.c_uint32, C.POINTER(AkCard), C.POINTER(AkRevlog)]
    lib.h_next_intervals.argtypes = [C.POINTER(AkCard), C.POINTER(AkConfig), C.POINTER(AkTiming),
                                     C.POINTER(C.c_uint32)]
    return lib


def local_mins_west(ts: int) -> int:
    return -time.localtime(ts).tm_gmtoff // 60


def cfg_from_anki(col, conf: dict) -> AkConfig:
    """What the exporter does: deck options + collection flags -> AkConfig."""
    c = AkConfig()
    new, lapse, rev = conf["new"], conf["lapse"], conf["rev"]
    for i, v in enumerate(new["delays"]):
        c.learn_steps[i] = v
    c.n_learn_steps = len(new["delays"])
    for i, v in enumerate(lapse["delays"]):
        c.relearn_steps[i] = v
    c.n_relearn_steps = len(lapse["delays"])
    params = conf.get("fsrsParams6") or conf.get("fsrsParams5") or conf.get("fsrsWeights") or []
    for i, v in enumerate(params):
        c.fsrs_params[i] = v
    c.n_fsrs_params = len(params)
    c.fsrs_enabled = bool(col.get_config("fsrs", False))
    from anki.config import Config
    c.fsrs_short_term_with_steps = col.get_config_bool(Config.Bool.FSRS_SHORT_TERM_WITH_STEPS_ENABLED)
    c.leech_suspend = lapse["leechAction"] == 0
    c.graduating_interval_good = new["ints"][0]
    c.graduating_interval_easy = new["ints"][1]
    c.maximum_review_interval = rev["maxIvl"]
    c.leech_threshold = lapse["leechFails"]
    c.minimum_lapse_interval = lapse["minInt"]
    c.cap_answer_time_to_secs = conf["maxTaken"]
    c.initial_ease = new["initialFactor"] / 1000.0
    c.hard_multiplier = rev["hardFactor"]
    c.easy_multiplier = rev["ease4"]
    c.interval_multiplier = rev["ivlFct"]
    c.lapse_multiplier = lapse["mult"]
    c.desired_retention = conf["desiredRetention"]
    return c


def cutoff_from_anki(col) -> AkDayCutoff:
    d = AkDayCutoff()
    d.creation_secs = col.crt
    off = col.get_config("creationOffset", None)
    d.has_creation_mins_west = off is not None
    d.creation_mins_west = off or 0
    roll = col.get_config("rollover", None)
    # Anki sets a missing rollover to 4 the first time it needs it.
    d.has_rollover_hour = 1
    d.rollover_hour = 4 if roll is None else roll
    return d


def akcard_from_anki(card) -> AkCard:
    a = AkCard()
    a.id = card.id
    a.ctype = card.type
    a.queue = card.queue
    a.due = card.due
    a.interval = card.ivl
    a.ease_factor = card.factor
    a.reps = card.reps
    a.lapses = card.lapses
    a.remaining_steps = card.left
    if card.original_position is not None:
        a.has_original_position, a.original_position = 1, card.original_position
    if card.memory_state is not None:
        a.has_memory_state = 1
        a.stability = card.memory_state.stability
        a.difficulty = card.memory_state.difficulty
    if card.desired_retention is not None:
        a.has_desired_retention, a.desired_retention = 1, card.desired_retention
    if card.decay is not None:
        a.has_decay, a.decay = 1, card.decay
    if card.last_review_time is not None:
        a.has_last_review_time, a.last_review_time = 1, card.last_review_time
    return a


FIELDS = ["ctype", "queue", "due", "interval", "ease_factor", "reps", "lapses",
          "remaining_steps", "has_original_position", "original_position",
          "has_memory_state", "has_last_review_time", "last_review_time"]
FLOATS = ["stability", "difficulty", "desired_retention", "decay"]


def randomize(card, rng: random.Random, today: int, now: int, n_steps: int, n_relearn: int):
    from anki.cards import FSRSMemoryState
    kind = rng.choice(["new", "learn", "daylearn", "review", "review", "review", "relearn"])
    card.reps = 0 if kind == "new" else rng.randint(1, 40)
    card.lapses = 0 if kind in ("new", "learn", "daylearn") else rng.randint(0, 12)
    card.factor = 0 if kind == "new" else rng.randint(1300, 3500)
    card.original_position = None if kind == "new" else rng.randint(0, 500)
    if kind == "new":
        card.type, card.queue, card.due, card.ivl, card.left = 0, 0, rng.randint(0, 1000), 0, 0
        card.memory_state = None
        card.last_review_time = None
        return kind
    card.memory_state = FSRSMemoryState(stability=rng.uniform(0.05, 300.0), difficulty=rng.uniform(1.0, 10.0))
    if kind == "learn":
        card.type, card.queue, card.ivl = 1, 1, 0
        card.left = rng.randint(1, max(1, n_steps))
        card.due = now - rng.randint(-600, 4000)
        card.last_review_time = now - rng.randint(60, 5000)
    elif kind == "daylearn":
        card.type, card.queue, card.ivl = 1, 3, 0
        card.left = rng.randint(1, max(1, n_steps))
        card.due = today - rng.randint(0, 5)
        card.last_review_time = now - 86400 * rng.randint(1, 6)
    elif kind == "review":
        card.type, card.queue, card.left = 2, 2, 0
        card.ivl = rng.randint(1, 500)
        card.due = today + rng.randint(-60, 5)
        elapsed = max(0, card.ivl - (card.due - today))
        card.last_review_time = now - 86400 * elapsed - rng.randint(0, 80000)
    else:
        card.type, card.ivl = 3, rng.randint(1, 300)
        if rng.random() < 0.7:
            card.queue = 1
            card.due = now - rng.randint(-600, 4000)
        else:
            card.queue = 3
            card.due = today - rng.randint(0, 3)
        card.left = rng.randint(1, max(1, n_relearn))
        card.last_review_time = now - rng.randint(60, 86400 * 3)
    return kind


SCENARIOS = {
    "fsrs-default": dict(fsrs=True, params=[], learn=[1.0, 10.0], relearn=[10.0]),
    "fsrs-custom21": dict(fsrs=True, params=[0.3, 1.1, 3.0, 12.0, 6.0, 0.9, 2.5, 0.01, 1.6, 0.2, 0.9,
                                             1.5, 0.07, 0.3, 1.7, 0.55, 2.2, 0.5, 0.1, 0.06, 0.25],
                          learn=[1.0, 10.0, 60.0], relearn=[10.0]),
    "fsrs-19-nosteps": dict(fsrs=True, params=[0.4, 1.2, 3.1, 15.0, 7.1, 0.5, 1.8, 0.01, 1.5, 0.12, 1.0,
                                               1.9, 0.11, 0.29, 2.3, 0.25, 2.9, 0.5, 0.3],
                            learn=[], relearn=[]),
    "fsrs-shortterm-steps": dict(fsrs=True, params=[], learn=[1.0, 10.0], relearn=[10.0], short=True),
    "sm2": dict(fsrs=False, params=[], learn=[1.0, 10.0], relearn=[10.0]),
    "sm2-day-steps": dict(fsrs=False, params=[], learn=[30.0, 1440.0, 4320.0], relearn=[1440.0]),
}


def run(n: int, seed: int) -> int:
    from anki.collection import Collection
    from anki.config import Config
    from anki.scheduler.v3 import CardAnswer

    lib = load_lib()
    rng = random.Random(seed)
    failures = 0
    total = 0
    for name, sc in SCENARIOS.items():
        d = tempfile.mkdtemp()
        col = Collection(os.path.join(d, "c.anki2"))
        col.set_config("fsrs", sc["fsrs"])
        col.set_config_bool(Config.Bool.FSRS_SHORT_TERM_WITH_STEPS_ENABLED, sc.get("short", False))
        conf = col.decks.config_dict_for_deck_id(1)
        conf["fsrsParams6"] = sc["params"] if len(sc["params"]) == 21 else []
        conf["fsrsParams5"] = sc["params"] if len(sc["params"]) == 19 else []
        conf["new"]["delays"] = sc["learn"]
        conf["lapse"]["delays"] = sc["relearn"]
        conf["lapse"]["leechAction"] = rng.choice([0, 1])
        conf["lapse"]["leechFails"] = 3
        col.decks.update_config(conf)
        conf = col.decks.config_dict_for_deck_id(1)
        model = col.models.by_name("Basic")
        note = col.new_note(model)
        note["Front"], note["Back"] = "q", "a"
        col.add_note(note, 1)
        cid = note.card_ids()[0]
        cfg = cfg_from_anki(col, conf)
        cutoff = cutoff_from_anki(col)
        mism = 0
        for i in range(n):
            today = col.sched.today
            now = int(time.time())
            card = col.get_card(cid)
            kind = randomize(card, rng, today, now, len(sc["learn"]), len(sc["relearn"]))
            col.update_card(card)
            for rating in (1, 2, 3, 4):
                card = col.get_card(cid)
                if kind != "new" and card.memory_state is None and sc["fsrs"]:
                    continue
                before = akcard_from_anki(card)
                card.timer_started = time.time() - rng.uniform(1, 90)
                states = col._backend.get_scheduling_states(cid)
                ans = col.sched.build_answer(card=card, states=states, rating=rating - 1)  # proto: AGAIN=0
                at_ms = ans.answered_at_millis
                col.sched.answer_card(ans)
                after = col.get_card(cid)
                rl = col.db.first(
                    "select id, ease, ivl, lastIvl, factor, time, type from revlog where cid=? order by id desc limit 1",
                    cid)
                # ours
                t = AkTiming()
                lib.h_timing(C.byref(cutoff), at_ms // 1000, local_mins_west(at_ms // 1000), C.byref(t))
                oc, orv = AkCard(), AkRevlog()
                rc = lib.h_answer(C.byref(before), C.byref(cfg), C.byref(t), rating, at_ms,
                                  ans.milliseconds_taken, C.byref(oc), C.byref(orv))
                total += 1
                exp = akcard_from_anki(after)
                diffs = []
                if rc != 0:
                    diffs.append(f"rc={rc}")
                else:
                    if t.days_elapsed != today:
                        diffs.append(f"today {t.days_elapsed}!={today}")
                    for f in FIELDS:
                        if getattr(oc, f) != getattr(exp, f):
                            diffs.append(f"{f}: ours={getattr(oc, f)} anki={getattr(exp, f)}")
                    for f in FLOATS:
                        a, b = getattr(oc, f), getattr(exp, f)
                        if abs(a - b) > 1e-4 * max(1.0, abs(b)):
                            diffs.append(f"{f}: ours={a} anki={b}")
                    ours_rl = (orv.id, orv.button_chosen, orv.interval, orv.last_interval,
                               orv.ease_factor, orv.taken_millis, orv.review_kind)
                    if tuple(rl) != ours_rl:
                        diffs.append(f"revlog: ours={ours_rl} anki={tuple(rl)}")
                if diffs:
                    mism += 1
                    if mism <= 8:
                        print(f"[{name}] {kind} rating={rating}: " + "; ".join(diffs))
                # restore for next rating
                restore = col.get_card(cid)
                for f, v in (("type", card.type), ("queue", card.queue), ("due", card.due), ("ivl", card.ivl),
                             ("factor", card.factor), ("reps", card.reps), ("lapses", card.lapses),
                             ("left", card.left), ("original_position", card.original_position),
                             ("memory_state", card.memory_state), ("last_review_time", card.last_review_time)):
                    setattr(restore, f, v)
                col.update_card(restore)
                col.db.execute("delete from revlog where cid=?", cid)
        print(f"{name}: {mism} mismatches")
        failures += mism
        col.close()
    print(f"total answers compared: {total}, mismatches: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    sys.exit(run(a.n, a.seed))
