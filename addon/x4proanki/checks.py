"""What a sync checks before it changes anything (docs/DESIGN.md section 6):
the reader's files can be read, its firmware reads what this add-on writes, and (over
Wi-Fi) its clock is right now, as Anki's sync checks. What the reader recorded is
trusted. A failed check stops the sync with a message; the collection and the reader
stay as they are.
"""

from __future__ import annotations

import os

from . import fmt, readerstate
from .merger import NewerLogError, read_log


class StopSync(Exception):
    """The sync cannot go on; the message says why and what to do. Nothing was changed."""


# Anki refuses to sync when the clocks differ by more than 5 minutes (rslib
# sync/collection/status.rs): the times that decide which change is later would be wrong.
CLOCK_SLACK_SECS = 300
CLOCK_ERROR = ("Unable to sync: the reader's clock is not set to the correct time. Set it on the reader in "
               "Settings > System > Clock, then sync again. Nothing was changed; its reviews stay on the reader.")


def before_sync(col, sd_root: str, state_dir: str, firmware: str | None = None,
                clock_offset: float | None = None) -> None:
    """`firmware`: the reader's version over Wi-Fi (/api/status "version"); for an SD
    card folder the version the reader left there (card_firmware) is used, and without
    one only the files are checked. `clock_offset`: over Wi-Fi, how far the reader's clock
    was from this computer's when it answered /api/status (seconds; an SD card folder
    cannot tell it)."""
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
    firmware = firmware if firmware is not None else card_firmware(sd_root)
    if firmware is not None:
        problem = fmt.firmware_problem(firmware)
        if problem:
            raise StopSync(problem)
    if clock_offset is not None and abs(clock_offset) > CLOCK_SLACK_SECS:
        raise StopSync(CLOCK_ERROR)


def card_firmware(sd_root: str) -> str | None:
    """The firmware version a reader left on its SD card: /anki/firmware.txt (written when
    the Anki screen opens, also when the reader cannot read the decks there). None: no
    reader has opened the card's decks."""
    try:
        with open(os.path.join(sd_root, fmt.SD_DIR, fmt.FIRMWARE_FILE), encoding="utf-8", errors="replace") as f:
            return f.readline().strip() or None
    except OSError:
        return None
