"""What a sync checks before it changes anything (docs/DESIGN.md section 6):
the reader's files can be read, its firmware reads what this add-on writes, and
its clock counts the same day as Anki. A failed check stops the sync with a
message; the collection and the reader stay as they are.
"""

from __future__ import annotations

import json
import os

from . import fmt, readerstate
from .merger import NewerLogError, read_log


class StopSync(Exception):
    """The sync cannot go on; the message says why and what to do. Nothing was changed."""


def before_sync(col, sd_root: str, state_dir: str, firmware: str | None = None) -> None:
    """`firmware`: the reader's version over Wi-Fi (/api/status "version"); for an SD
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
    if export and log is not None and state.get("export_id") == export.get("export_id"):
        problem = clock_problem(col, state_dir, export["export_id"], state, log)
        if problem:
            raise StopSync(problem)


def clock_problem(col, state_dir: str, export_id: str, state: dict, log) -> str | None:
    """The reader counts its days in another time zone than this computer: the day it
    gave its last answer (state.json "day", when it counted cards that day) is not the
    day Anki gives that answer's time. Nothing is said when the reader studied nothing
    today (no way to tell), nor twice about the same answer (the reader cannot take
    the day back, so after the time zone is set the same sync must go through)."""
    if not any(d.get("new") or d.get("rev") for d in state.get("decks", [])) or not log.answers:
        return None
    last = max(e.answered_ms for e in log.answers) // 1000
    # Anki's day number of that time: today's, less the day cutoffs since.
    day = col.sched.today - (col.sched.day_cutoff - 1 - last) // 86400
    if day == state.get("day"):
        return None
    told = os.path.join(state_dir, "clock-told.txt")
    key = f"{export_id}:{last}"
    try:
        with open(told, encoding="utf-8") as f:
            if f.read().strip() == key:
                return None
    except OSError:
        pass
    os.makedirs(state_dir, exist_ok=True)
    with open(told, "w", encoding="utf-8") as f:
        f.write(key)
    return ("The reader's clock is not in this computer's time zone: it counted its last answer on another day "
            "than Anki does, so daily limits and today's counts would not match. On the reader, set the time "
            "zone in Settings > System > Clock, then sync again. Nothing was changed.")
