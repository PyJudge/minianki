"""New and missed opens by touch: after an Again, the deck list's "New and missed"
row (under its section heading) opens the practice round when tapped, as the deck
rows do. A tap once looked up the row by its practice code (1000 + deck), found no
such row and did nothing; buttons, which use the row's place, still worked.
When the round is over, Again practises again and Good (Exit) leaves.

    python tools/test_practice.py      (Anki oracle venv; simulator_x4_pro built)
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The simulator reads the time in UTC (no time zone is set on it); Anki here must count
# days in the same zone, or the two disagree from the day's start hour to that hour UTC.
os.environ["TZ"] = "UTC"
time.tzset()

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_queue_order as q  # noqa: E402

FW = q.FW
BUTTONS = bool(os.environ.get("SIM_BUTTONS"))  # button-only boards (X3, X4, X4C): SIM_BUTTONS=1 SIM_BIN=...
AGAIN, GOOD, MENU, UNDO = "TAP:295,760", "TAP:415,760", "TAP:68,760", "TAP:180,760"
DECK_MENU = MENU  # the deck list's Menu: the box below the list, the Left key on button boards
if BUTTONS:
    AGAIN, GOOD, MENU, UNDO, DECK_MENU = "LEFT", "RIGHT", "BACK", "ENTER", "LEFT"


def open_row(y: int) -> str:
    """Opens the deck list row at height y: a tap, or on button boards the third row
    (one deck: the deck, All decks, the deck's practice row)."""
    return "DOWN DOWN ENTER" if BUTTONS else f"TAP:200,{y}"


def run(sd: str, steps: list[str], shot: str | None = None) -> list[str]:
    t, keys, shots = 2500, [], []
    for s in " ".join(steps).split():  # a step may hold several keys; PAUSE only waits
        if s != "PAUSE":
            keys.append(f"{t}:{s}")
        t += 1500
    if shot:
        shots.append(f"{t}:qa-shots/{shot}.bmp")
        t += 1500
    keys.append(f"{t + 1000}:QUIT")
    env = dict(os.environ, CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=";".join(keys), CROSSPOINT_SIM_SCREENSHOTS=";".join(shots))
    if not shot:
        env["SDL_VIDEODRIVER"] = "dummy"
    (FW / "qa-shots").mkdir(exist_ok=True)
    sim = os.environ.get("SIM_BIN") or str(FW / ".pio/build/simulator_x4_pro/program")
    r = subprocess.run([sim], cwd=FW, env=env, capture_output=True, text=True, timeout=300)
    return [line.split("SCREEN:", 1)[1].strip() for line in (r.stdout + r.stderr).splitlines() if "SCREEN:" in line]


def text_bands(bmp: str) -> list[tuple[int, int]]:
    """Rows of dark pixels in a 32-bit screenshot, in 480x800 touch coordinates."""
    b = open(bmp, "rb").read()
    off = struct.unpack_from("<I", b, 10)[0]
    w, h = struct.unpack_from("<ii", b, 18)
    height = abs(h)

    def dark(y: int) -> bool:
        row = off + ((height - 1 - y) if h > 0 else y) * w * 4
        return any(sum(b[row + 4 * x: row + 4 * x + 3]) < 384 for x in range(0, w, 3))

    bands, start = [], None
    for y in range(height):
        if dark(y) and start is None:
            start = y
        elif not dark(y) and start is not None:
            bands.append((start * 800 // height, (y - 1) * 800 // height))
            start = None
    return bands


def main() -> int:
    tmp = tempfile.mkdtemp()
    sd, _, _ = q.build(tmp, 0, 0, "")
    # Open the deck, answer the first card Again, leave by the menu (its last item),
    # and take a picture of the deck list.
    shown = run(sd, ["ENTER", "ENTER", AGAIN, AGAIN, MENU, "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"], "practice_decks")
    ok = bool(shown) and "New and missed" in shown[-1]
    print(("ok   " if ok else "FAIL ") + f"the deck list has a New and missed row: {shown[-1:]}")
    # The row is the last text above the Menu button (the bottom 80 px).
    rows = [band for band in text_bands(str(FW / "qa-shots/practice_decks.bmp")) if band[1] < 700]
    y = (rows[-1][0] + rows[-1][1]) // 2
    shown = run(sd, ["ENTER", open_row(y)])
    opened = bool(shown) and " left " in f" {shown[-1]} "
    print(("ok   " if opened else "FAIL ") + f"tapping it (y={y}) opens the practice round: {shown[-1:]}")
    ok &= opened
    # Good drops the one card and ends the round; on that end screen Again goes round
    # again and Good (labelled Exit) goes back to the deck list.
    shown = run(sd, ["ENTER", open_row(y), AGAIN, GOOD])
    done = bool(shown) and "Practice round finished" in shown[-1] and shown[-1].split(" | ")[-2:] == ["Again", "Exit"]
    print(("ok   " if done else "FAIL ") + f"the round ends with Again / Exit: {shown[-1:]}")
    shown = run(sd, ["ENTER", open_row(y), AGAIN, GOOD, AGAIN])
    again = bool(shown) and " left " in f" {shown[-1]} "
    print(("ok   " if again else "FAIL ") + f"Again there practises again: {shown[-1:]}")
    shown = run(sd, ["ENTER", open_row(y), AGAIN, GOOD, GOOD])
    left = bool(shown) and "New and missed" in shown[-1] and "Practice" not in shown[-1]
    print(("ok   " if left else "FAIL ") + f"Good there goes back to the deck list: {shown[-1:]}")
    ok &= done and again and left
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
