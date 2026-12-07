"""ctypes binding of ankicore (Anki 26.09.5 scheduler, built by tools/hostlib).

Layouts match ankicore/include/ankicore.h. The add-on uses AkCard as the card
record on the SD card; the tests answer cards through the library as the reader does.
"""

from __future__ import annotations

import ctypes as C
import sys
from pathlib import Path


def default_lib_path() -> Path:
    here = Path(__file__).resolve().parent
    name = {"darwin": "libankicore_host.dylib", "win32": "ankicore_host.dll"}.get(sys.platform, "libankicore_host.so")
    return here / name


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


def load_lib(path: str | None = None):
    lib = C.CDLL(path or str(default_lib_path()))
    lib.h_timing.argtypes = [C.POINTER(AkDayCutoff), C.c_int64, C.c_int32, C.POINTER(AkTiming)]
    lib.h_answer.argtypes = [C.POINTER(AkCard), C.POINTER(AkConfig), C.POINTER(AkTiming), C.c_uint8,
                             C.c_int64, C.c_uint32, C.POINTER(AkCard), C.POINTER(AkRevlog)]
    lib.h_next_intervals.argtypes = [C.POINTER(AkCard), C.POINTER(AkConfig), C.POINTER(AkTiming),
                                     C.POINTER(C.c_uint32)]
    return lib


assert C.sizeof(AkCard) == 72, C.sizeof(AkCard)
