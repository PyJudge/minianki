"""What a sync checks before it changes anything (docs/DESIGN.md section 6):
the reader's files can be read, its firmware reads what this add-on writes, and
its clock counts the same day as Anki. A failed check stops the sync with a
message; the collection and the reader stay as they are.
"""

from __future__ import annotations

import json
import os
import time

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

    firmware = firmware if firmware is not None else card_firmware(sd_root)
    if firmware is not None:
        problem = fmt.firmware_problem(firmware)
        if problem:
            raise StopSync(problem)
    # The reader's day is compared with this collection's only for this collection's decks
    # (another collection counts its days from another date: the sync asks about that instead).
    ours = export is not None and export.get("collection") in (None, fmt.collection_id(col))
    if not clock_ok and ours and log is not None and state.get("export_id") == export.get("export_id"):
        problem = clock_problem(col, state, log)
        if problem:
            raise ClockProblem(problem)


def card_firmware(sd_root: str) -> str | None:
    """The firmware version a reader left on its SD card: /anki/firmware.txt (written when
    the Anki screen opens, also when the reader cannot read the decks there), else the
    "fw" of its state.json (a 1.1.0 reader, written once it has read the decks). None:
    no reader has opened the card's decks."""
    anki = os.path.join(sd_root, fmt.SD_DIR)
    try:
        with open(os.path.join(anki, fmt.FIRMWARE_FILE), encoding="utf-8", errors="replace") as f:
            version = f.read().strip()
        if version:
            return version
    except OSError:
        pass
    try:
        fw = (readerstate.read_json(os.path.join(anki, "state.json")) or {}).get("fw")
    except (OSError, ValueError):
        fw = None
    return fw if isinstance(fw, str) else None


def days_before(now: float, then: float, rollover: int) -> int:
    """How many of Anki's days `then` is before `now` (fmt.local_day: by local dates, so a
    day of 23 or 25 hours, when the clocks change, is still one day)."""
    return (fmt.local_day(now, rollover) - fmt.local_day(then, rollover)).days


def clock_problem(col, state: dict, log) -> str | None:
    """The reader counts its days in another time zone than this computer: the day it
    gave its last answer (state.json "day", when it counted cards that day) is not the
    day Anki gives that answer's time. Nothing is said when the reader studied nothing
    today (no way to tell)."""
    if not any(d.get("new") or d.get("rev") for d in state.get("decks", [])) or not log.answers:
        return None
    last = max(e.answered_ms for e in log.answers) // 1000
    # Anki's day number of that time: today's, less the days since.
    day = col.sched.today - days_before(time.time(), last, fmt.rollover_hour(col))
    if day == state.get("day"):
        return None
    return ("The reader's clock is not in this computer's time zone: it counted its last answer on another day "
            "than Anki does, so daily limits and today's counts would not match. On the reader, set the time "
            "zone in Settings > System > Clock.")
