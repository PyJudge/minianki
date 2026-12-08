"""A reader without memory to read state.json (today's counts, practice lists, buried
notes) must not start an empty day: its next save would replace the file. It says
"Not enough memory: restart the reader" and leaves the file as it is. A missing
state.json is another matter: the day starts empty.

Run on the X3 simulator (no PSRAM: allocations are checked against the free heap,
which the simulator takes from CROSSPOINT_SIM_MAX_ALLOC_HEAP).

    python tools/test_reader_memory.py      (Anki oracle venv; needs the X3 simulator built)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The simulator reads the time in UTC; Anki here must count days in the same zone.
os.environ["TZ"] = "UTC"
time.tzset()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))
sys.path.insert(0, str(ROOT / "tools"))

from x4proanki.exporter import export_decks  # noqa: E402

LAYOUT_RESERVE = 40 * 1024  # AnkiStore.cpp canAllocate: CARD_LAYOUT_MIN_MAX_ALLOC stays free
ok = True


def check(cond: bool, msg: str, seen=None) -> None:
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg + ("" if cond else f": {seen}"))


def deck_list(sd: str, max_alloc: int | None) -> str:
    """The reader's deck list screen (its text), opened with `max_alloc` bytes as the
    largest free block (None: plenty)."""
    fw = ROOT / "firmware"
    sim = os.environ.get("SIM_BIN") or str(fw / ".pio/build/simulator_x3/program")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CROSSPOINT_SIM_")}
    env.update(SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT="2500:ENTER;6000:QUIT")
    if max_alloc is not None:
        env["CROSSPOINT_SIM_MAX_ALLOC_HEAP"] = str(max_alloc)
    r = subprocess.run([sim], cwd=fw, env=env, capture_output=True, text=True, timeout=120)
    screens = [ln.split("SCREEN:", 1)[1] for ln in (r.stdout + r.stderr).splitlines() if "SCREEN:" in ln]
    return screens[-1] if screens else ""


def main() -> int:
    from testclock import Collection

    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("Memory")
    for i in range(4):
        note = col.new_note(col.models.by_name("Basic"))
        note["Front"], note["Back"] = f"q{i}", f"a{i}"
        col.add_note(note, did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"), device="x3")
    col.close()
    export_size = os.path.getsize(os.path.join(sd, "anki", "export.json"))
    state_path = os.path.join(sd, "anki", "state.json")
    state = json.load(open(state_path))
    state["decks"][0].update(new=2, mistakes=[0, 1])  # studied today on the reader
    # As long as a state.json with many decks and practice lists (the reader reads up to 32 KB).
    text = json.dumps(state) + " " * 20000
    open(state_path, "w").write(text)

    # Memory for export.json, not for state.json.
    screen = deck_list(sd, LAYOUT_RESERVE + export_size + 2048)
    check("Not enough memory: restart the reader" in screen and "Memory |" not in screen,
          "no memory to read state.json: the reader says so and lists no decks", screen)
    check(open(state_path).read() == text, "and leaves state.json as it is")
    # Not even for export.json: the same message, not "damaged".
    screen = deck_list(sd, LAYOUT_RESERVE + 100)
    check("Not enough memory: restart the reader" in screen and "damaged" not in screen,
          "no memory to read export.json: the same message", screen)
    check(open(state_path).read() == text, "state.json is still as it was")
    # With memory: today's counts are those of state.json (2 of the 4 new cards studied;
    # the reader may save the file again, with what it read).
    screen = deck_list(sd, None)
    check("Memory | 4  0  0" in screen and "New and missed" in screen, "with memory: the decks, and today's practice list",
          screen)
    after = json.load(open(state_path))
    check(after["decks"][0]["new"] == 2 and after["decks"][0]["mistakes"] == [0, 1], "today's counts are kept", after)
    # A damaged state.json is only today's data: the day starts empty (the add-on reads it so too).
    open(state_path, "w").write(text[:40])
    screen = deck_list(sd, None)
    check("Memory | 4  0  0" in screen and "New and missed" not in screen and "Not enough memory" not in screen,
          "a damaged state.json: the day starts empty", screen)
    os.remove(state_path)
    screen = deck_list(sd, None)
    check("Memory | 4  0  0" in screen and "Not enough memory" not in screen, "no state.json: the day starts empty",
          screen)

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
