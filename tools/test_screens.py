"""Card screens on the reader (1.3.0, images 1.3.1): pages laid out a few at a time, Undo back to
the screen a card was answered on, and a card that cannot be laid out never stops
study.

1. Parity: paging through long and short cards shows the same page text as a
   reference simulator built earlier (REF_SIM: the full-side layout before 1.3.0,
   or any later release).
2. Undo after answering on the answer's 3rd page shows that page again.
3. A card whose HTML cannot be parsed is shown as plain text (also one whose
   <style> is cut off, which once looped forever).
4. With too little memory for any layout, cards show "cannot be shown" and
   Again/Good still answer them (the log gets the answers).
5. Two Undos in a row: the first card comes back on the answer page it was
   answered on. Paging back from the answer to the question keeps Again/Good
   rating the card, also after Undo returns to that question page.
6. Image cards: the add-on writes each image's .pxc holding only black and white
   dots (what the screen shows); the reader takes it as is (no PNG decode, the
   file stays as written, so its size matched the layout), and every draw uses
   the pixels read ahead into PSRAM (no "Loading from cache" from the SD card).

    REF_SIM=/path/to/old/program python tools/test_screens.py   (Anki oracle venv)
Without REF_SIM the parity check is skipped.
"""

from __future__ import annotations

import glob
import os
import shutil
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from x4proanki.exporter import export_decks  # noqa: E402

FW = Path(__file__).resolve().parents[1] / "firmware"
GOOD, UNDO = "TAP:410,760", "TAP:180,760"
NEXT_PAGE, PREV_PAGE = "SWIPE:240,600,240,200", "SWIPE:240,200,240,600"
# Unparsable card sides, written into text.bin over a placeholder of the same length.
BROKEN = ["<b><i>plain fallback works</b></i>", "<b><i>cut style</b></i><style>x</"]
MARKS = [f"MARK{i}" + "X" * (len(b) - 5) for i, b in enumerate(BROKEN)]


def long_text(tag: str, n: int) -> str:
    return "".join(f"<div>{tag} line {i} with some words to fill the width of the screen</div>" for i in range(n))


def build(tmp: str) -> str:
    from anki.collection import Collection

    os.makedirs(tmp, exist_ok=True)
    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("S")
    conf = col.decks.config_dict_for_deck_id(did)
    conf["new"]["perDay"] = 100
    col.decks.update_config(conf)
    m = col.models.by_name("Basic")
    for front, back in [
        (long_text("Qa", 60), long_text("Aa", 60)),  # long question, long answer (answer alone)
        ("short question b", "short answer b"),  # question and answer on one page
        ("short question c", long_text("Ac", 45)),  # answer alone, a few pages
        (MARKS[0], "answer d"),  # made unparsable below
        (MARKS[1], "answer e"),
    ]:
        n = col.new_note(m)
        n["Front"], n["Back"] = front, back
        col.add_note(n, did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"))
    col.close()
    text = Path(sd, "anki", "decks", str(did), "text.bin")
    data = text.read_bytes()
    for mark, broken in zip(MARKS, BROKEN):
        assert mark.encode() in data and len(mark) == len(broken)
        data = data.replace(mark.encode(), broken.encode())
    text.write_bytes(data)
    return sd


def build_images(tmp: str) -> str:
    from anki.collection import Collection
    from PyQt6.QtGui import QColor, QImage

    os.makedirs(tmp, exist_ok=True)
    col = Collection(os.path.join(tmp, "c.anki2"))
    did = col.decks.id("S")
    names = []
    for i, (w, h) in enumerate([(600, 450), (300, 200)]):
        q = QImage(w, h, QImage.Format.Format_RGB32)
        for y in range(h):
            for x in range(w):
                q.setPixelColor(x, y, QColor((x * 255) // w, (y * 255) // h, 128))
        path = os.path.join(tmp, f"g{i}.png")
        q.save(path)
        names.append(col.media.add_file(path))
    m = col.models.by_name("Basic")
    for front, back in [(f'pic a<img src="{names[0]}">', "back a"), ("pic b", f'<img src="{names[1]}"> back b'),
                        (f'pic c<img src="{names[1]}">', f'<img src="{names[0]}">')]:
        n = col.new_note(m)
        n["Front"], n["Back"] = front, back
        col.add_note(n, did)
    sd = os.path.join(tmp, "sd")
    export_decks(col, [did], sd, os.path.join(tmp, "state"))
    col.close()
    return sd


def run_log(sim: str, sd: str, steps: list[str]) -> str:
    t, keys = 2500, []
    for s in ["ENTER", "ENTER"] + steps:
        keys.append(f"{t}:{s}")
        t += 900
    keys.append(f"{t + 1500}:QUIT")
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=";".join(keys))
    r = subprocess.run([sim], cwd=FW, env=env, capture_output=True, text=True, timeout=600)
    return r.stdout + r.stderr


def run(sim: str, sd: str, steps: list[str], heap: int | None = None) -> list[str]:
    """Card screens shown, in order (each as its words after the header)."""
    t, keys = 2500, []
    for s in ["ENTER", "ENTER"] + steps:
        keys.append(f"{t}:{s}")
        t += 900
    keys.append(f"{t + 1500}:QUIT")
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT=";".join(keys))
    if heap is not None:
        env["CROSSPOINT_SIM_FREE_HEAP"] = str(heap)
    r = subprocess.run([sim], cwd=FW, env=env, capture_output=True, text=True, timeout=600)
    shown: list[str] = []
    for line in (r.stdout + r.stderr).splitlines():
        if "SCREEN:" not in line:
            continue
        parts = [p.strip() for p in line.split("SCREEN:", 1)[1].split("|")]
        # Card screens: "<battery> | S | <counts and page> | <card text> ... | Again | Good ..."
        if len(parts) > 4 and parts[1] == "S":
            body = " ".join(parts[3:])
            if not shown or shown[-1] != body:
                shown.append(body)
    return shown


def answers(sd: str) -> int:
    log = Path(sd, "anki", "reviews.log")
    return sum(line.startswith("A,") for line in log.read_text().splitlines()) if log.exists() else 0


def check(cond: bool, msg: str) -> bool:
    print(("ok   " if cond else "FAIL ") + msg)
    return cond


def main() -> int:
    new_sim = os.environ.get("SIM_BIN") or str(FW / ".pio/build/simulator_x4_pro/program")
    ok = True
    tmp = tempfile.mkdtemp()
    try:
        # 1. Parity on the three good cards: page to the end, back, reveal, page to
        #    the end, back once (never from the answer's first page, which now
        #    returns to the question's end), then Good.
        steps = []
        for _ in range(3):
            steps += [NEXT_PAGE] * 6 + [PREV_PAGE] * 2 + [GOOD] + [NEXT_PAGE] * 6 + [PREV_PAGE, GOOD]
        ref = os.environ.get("REF_SIM")
        if ref:
            a = run(ref, build(os.path.join(tmp, "p1")), steps)
            b = run(new_sim, build(os.path.join(tmp, "p2")), steps)
            # The last screen is card d: plain text now; a reference from before 1.3.0
            # (the full-side layout) showed an error there, a later one the same text.
            ok &= check(len(a) > 10, f"reference shows {len(a)} distinct screens")
            ok &= check(a[:-1] == b[:-1], f"same {len(a) - 1} screens as the reference")
            ok &= check("plain fallback works" in b[-1] and ("could not be laid out" in a[-1] or a[-1] == b[-1]),
                        "card d: plain text (the reference: an error before 1.3.0, else the same)")
            if a[:-1] != b[:-1]:
                for i, (x, y) in enumerate(zip(a, b)):
                    if x != y:
                        print("   first difference at", i, "\n   ref:", x[:60], "\n   new:", y[:60])
                        break
        else:
            print("skip parity (no REF_SIM)")

        # 2. Undo returns to the answer's 3rd page of card a.
        sd = build(os.path.join(tmp, "u"))
        shown = run(new_sim, sd, [GOOD, NEXT_PAGE, NEXT_PAGE, GOOD, UNDO])
        answer_pages = [s for s in shown if s.startswith("Aa line")]
        ok &= check(len(answer_pages) >= 3, f"card a's answer has {len(answer_pages)} pages shown")
        if len(answer_pages) >= 3:
            third = answer_pages[2]
            ok &= check(shown[-1] == third, "Undo shows the answer page the card was answered on")
            ok &= check(any(s.startswith("short question b") for s in shown), "card b came up before Undo")

        # 3. The unparsable card shows as plain text, and can be answered.
        sd = build(os.path.join(tmp, "f"))
        steps = [GOOD, GOOD] * 5  # each card: show the answer, then rate it
        shown = run(new_sim, sd, steps)
        ok &= check(any("plain fallback works" in s for s in shown),
                    "the unparsable card is shown as plain text")
        ok &= check(any(s.startswith("cut style") for s in shown), "the card with a cut-off <style> too")
        ok &= check(answers(sd) == 5, "all five cards answered")

        # 4. No memory for any layout: "cannot be shown", and answering goes on.
        sd = build(os.path.join(tmp, "m"))
        shown = run(new_sim, sd, [GOOD, GOOD, GOOD, GOOD], heap=50000)
        ok &= check(any("This card cannot be shown." in s for s in shown), "cards show 'cannot be shown'")
        ok &= check(answers(sd) == 2, "two cards answered without any layout")

        # 5. Undo twice: card a back on its answer's 2nd page.
        sd = build(os.path.join(tmp, "uu"))
        shown = run(new_sim, sd, [GOOD, NEXT_PAGE, GOOD, GOOD, GOOD, UNDO, UNDO])
        pages = [s for s in shown if s.startswith("Aa line")]
        ok &= check(len(pages) >= 2 and shown[-1] == pages[1], "second Undo shows card a's answer page 2")
        ok &= check(answers(sd) == 2 and "short question c" in " ".join(shown), "two answers, then card c, before Undo")
        # Back from the answer to the question's end, then Good rates card a; Undo
        # comes back to that question page, where Good still rates.
        sd = build(os.path.join(tmp, "pb"))
        shown = run(new_sim, sd, [GOOD, PREV_PAGE, GOOD])
        ok &= check(len(shown) >= 3 and shown[-2].startswith("Qa line") and shown[-1].startswith("short question b"),
                    "question end after the answer, then Good goes on to card b")
        ok &= check(answers(sd) == 1, "Good on the question after the answer rated the card")
        sd = build(os.path.join(tmp, "pbu"))
        shown = run(new_sim, sd, [GOOD, PREV_PAGE, GOOD, UNDO, GOOD])
        ok &= check(len(shown) >= 5 and shown[-2].startswith("Qa line") and shown[-1].startswith("short question b"),
                    "Undo back to that question page, then Good goes on to card b")
        ok &= check(answers(sd) == 2, "Good there rated card a again")

        # 6. Image cards drawn from the add-on's .pxc, read ahead into the slots.
        sd = build_images(os.path.join(tmp, "img"))
        pxcs = sorted(glob.glob(os.path.join(sd, "anki", "decks", "*", "??", "*.pxc")))  # in the deck's folder
        pngs = sorted(glob.glob(os.path.join(sd, "anki", "decks", "*", "??", "*.png")))
        ok &= check(len(pxcs) == len(pngs) == 2, f"{len(pxcs)} .pxc for {len(pngs)} images")
        written = {p: open(p, "rb").read() for p in pxcs}
        log = run_log(new_sim, sd, [GOOD, GOOD] * 3)
        drawn = log.count("[IMG] Rendering image")
        ok &= check(drawn >= 4, f"{drawn} image draws")
        ok &= check(all(open(p, "rb").read() == d for p, d in written.items()) and "Decoding and caching" not in log,
                    "the reader used the add-on's .pxc (no PNG decode)")
        ok &= check("Loading from cache" not in log and "Invalid image cache" not in log,
                    "every draw used the pixels read ahead (no SD read while drawing)")
        ok &= check(all(struct.unpack("<HH", d[:4])[0] <= 434 for d in written.values()), "images at most 434 px wide")
        levels = {(b >> s) & 3 for d in written.values() for b in d[4:] for s in (0, 2, 4, 6)}
        ok &= check(levels <= {0, 3}, f"only black and white dots in the .pxc (levels {sorted(levels)})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
