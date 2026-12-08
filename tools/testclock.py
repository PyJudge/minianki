"""Test collections whose day ends 12 hours from now.

Anki and the reader start a new day at the collection's rollover hour (4 by default).
A test that runs across that hour sees its learning cards and today's counts change
in the middle (a failure that depends on the time of day). Tests open their
collections through this Collection, which moves the rollover 12 hours away from the
moment the test starts; the export carries it to the reader, so both sides agree.
"""

from __future__ import annotations

import time

from anki.collection import Collection as _Collection

_rollover: int | None = None


def rollover() -> int:
    """The hour, fixed at the first call (after a test has set TZ), 12 hours from now."""
    global _rollover
    if _rollover is None:
        _rollover = (time.localtime().tm_hour + 12) % 24
    return _rollover


def Collection(path: str, *args, **kwargs) -> _Collection:  # noqa: N802 — stands in for anki's class
    col = _Collection(path, *args, **kwargs)
    if col.get_config("rollover", None) != rollover():
        col.set_config("rollover", rollover())
    return col
