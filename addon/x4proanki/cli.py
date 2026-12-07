"""Command line use outside Anki (testing, or with Anki closed):

    python -m x4proanki.cli export COLLECTION.anki2 SD_ROOT --deck NAME [--deck NAME ...] [--font FILE]
                                   [--device x3|x4|x4c|x4pro]
    python -m x4proanki.cli merge  COLLECTION.anki2 SD_ROOT
"""

from __future__ import annotations

import argparse
import os
import sys

from . import fmt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="x4proanki")
    ap.add_argument("command", choices=["export", "merge"])
    ap.add_argument("collection")
    ap.add_argument("sd_root")
    ap.add_argument("--deck", action="append", default=[])
    ap.add_argument("--state-dir", default=None, help="where export snapshots are kept")
    ap.add_argument("--font", default=None, help="card font file (.ttf/.otf/.ttc); default: system font")
    ap.add_argument("--device", default=fmt.DEFAULT_DEVICE, choices=sorted(fmt.DEVICES), help="reader model")
    a = ap.parse_args(argv)

    from anki.collection import Collection

    from .exporter import export_decks
    from .merger import merge_log

    state_dir = a.state_dir or os.path.join(os.path.dirname(os.path.abspath(a.collection)), "x4proanki")
    col = Collection(a.collection)
    try:
        if a.command == "export":
            ids = [col.decks.id_for_name(n) for n in a.deck]
            if None in ids or not ids:
                print("unknown deck:", a.deck, file=sys.stderr)
                return 2
            rep = export_decks(col, ids, a.sd_root, state_dir, font_file=a.font, device=a.device)
        else:
            rep = merge_log(col, a.sd_root, state_dir)
        print(rep)
    finally:
        col.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
