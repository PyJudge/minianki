"""One add-on for every reader (fmt.DEVICES): an export for each device writes its
id to export.json and fits wide images to that device's card text width; the
merge takes the reviews of any device's export.

    QT_QPA_PLATFORM=offscreen python tools/test_devices.py      (Anki oracle venv)
"""

from __future__ import annotations

import glob
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge_edges import Reader  # noqa: E402
from x4proanki import fmt  # noqa: E402
from x4proanki.exporter import export_decks  # noqa: E402
from x4proanki.merger import merge_log  # noqa: E402

ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok  " if cond else "FAIL"), msg)


def main() -> int:
    from anki.collection import Collection
    from PyQt6.QtGui import QColor, QGuiApplication, QImage

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    tmp = tempfile.mkdtemp()
    col = Collection(os.path.join(tmp, "c.anki2"))
    img = QImage(1000, 300, QImage.Format.Format_RGB32)
    img.fill(QColor("gray"))
    img.save(os.path.join(col.media.dir(), "wide.png"))
    did = col.decks.id("D")
    n = col.new_note(col.models.by_name("Basic"))
    n["Front"], n["Back"] = 'wide <img src="wide.png">', "a"
    col.add_note(n, did)
    cid = col.find_cards("deck:D")[0]

    for device, info in fmt.DEVICES.items():
        label, width = info["label"], info["width"]
        sd = os.path.join(tmp, f"sd-{device}")
        os.makedirs(sd)
        export_decks(col, [did], sd, os.path.join(tmp, f"state-{device}"), device=device)
        export = json.load(open(os.path.join(sd, "anki", "export.json")))
        check(export["device"] == device, f"{label}: export.json device {export['device']}")
        # A deck's images are in its folder, each in the subfolder of its name's first two characters.
        pngs = glob.glob(os.path.join(sd, "anki", "decks", str(did), "??", "*.png"))
        check(all(os.path.basename(os.path.dirname(p)) == os.path.basename(p)[:2] for p in pngs), f"{label}: bucketed")
        w = QImage(pngs[0]).width() if pngs else 0
        check(w == width, f"{label}: the 1000 px image is {w} px wide (card text width {width})")
        # The reader answers; the same merge takes it whatever the device.
        reader = Reader(sd, export["export_id"])
        reader.answer(cid, 3, int(time.time() * 1000) + len(label))
        reader.write()
        before = col.db.scalar("select count() from revlog")
        rep = merge_log(col, sd, os.path.join(tmp, f"state-{device}"))
        check(rep.reviews == 1 and col.db.scalar("select count() from revlog") == before + 1,
              f"{label}: its review merged ({rep.reviews})")
    col.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
