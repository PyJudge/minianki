"""What a sync checks before it changes anything (docs/DESIGN.md section 6):
the reader's files can be read, its firmware reads what this add-on writes, and
its clock counts the same day as Anki. A failed check stops the sync with a
message; the collection and the reader stay as they are.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta

from . import fmt, readerstate
from .merger import NewerLogError, read_log


class StopSync(Exception):
    """The sync cannot go on; the message says why and what to do. Nothing was changed."""


class ClockProblem(StopSync):
    """The reader's clock looks set to another time zone. The user is asked: set it and
    merge anyway, or stop (nothing changed)."""


def before_sync(col, sd_root: str, state_dir: str, firmware: str | None = None, clock_ok: bool = False) -> None:
    """`clock_ok`: the user was told the time zone looks wrong and chose to merge anyway.
    `firmware`: the reader's version over Wi-Fi (/api/status "version"); for an SD
    card folder the version the reader left in state.json ("fw") is used, and
    without one only the files are checked."""
    anki = os.path.join(sd_root, fmt.SD_DIR)
    try:
        export = readerstate.reader_export(sd_root)
    except (OSError, ValueError) as e:
        raise StopSync(f"The reader's {fmt.SD_DIR}/export.json cannot be read ({e}), so which decks it has is "
                       "unknown.") from e
    try:
        with open(os.path.join(anki, "reviews.log"), encoding="utf-8", errors="replace") as f:
            log = read_log(f.read(), (export or {}).get("export_id"))
    except FileNotFoundError:
        log = None
    except (OSError, NewerLogError) as e:
        raise StopSync(f"The reader's reviews cannot be read: {e}") from e
    try:
        with open(os.path.join(anki, "state.json"), encoding="utf-8") as f:
            state = json.load(f)
        state = state if isinstance(state, dict) else {}
    except FileNotFoundError:
        state = {}
    except ValueError:
        state = {}  # only today's counts: the next export writes them anew
    except OSError as e:
        raise StopSync(f"The reader's {fmt.SD_DIR}/state.json cannot be read ({e}).") from e

    firmware = firmware if firmware is not None else state.get("fw")
    if firmware is not None:
        problem = fmt.firmware_problem(firmware)
        if problem:
            raise StopSync(problem)
    if not clock_ok and export and log is not None and state.get("export_id") == export.get("export_id"):
        problem = clock_problem(col, state, log)
        if problem:
            raise ClockProblem(problem)


def days_before(now: float, then: float, rollover: int) -> int:
    """How many of Anki's days `then` is before `now`: a day starts at the rollover hour of
    this computer's local time, so the dates are compared (a day of 23 or 25 hours, when
    the clocks change, is still one day)."""
    def day(t: float):
        return (datetime.fromtimestamp(t) - timedelta(hours=rollover)).date()

    return (day(now) - day(then)).days


def clock_problem(col, state: dict, log) -> str | None:
    """The reader counts its days in another time zone than this computer: the day it
    gave its last answer (state.json "day", when it counted cards that day) is not the
    day Anki gives that answer's time. Nothing is said when the reader studied nothing
    today (no way to tell)."""
    if not any(d.get("new") or d.get("rev") for d in state.get("decks", [])) or not log.answers:
        return None
    last = max(e.answered_ms for e in log.answers) // 1000
    # Anki's day number of that time: today's, less the days since.
    rollover = col.get_config("rollover", None)
    day = col.sched.today - days_before(time.time(), last, 4 if rollover is None else rollover)
    if day == state.get("day"):
        return None
    return ("The reader's clock is not in this computer's time zone: it counted its last answer on another day "
            "than Anki does, so daily limits and today's counts would not match. On the reader, set the time "
            "zone in Settings > System > Clock.")
