"""Which Anki decks are on the reader (see docs/DESIGN.md).

The reader keeps the choice: export.json (version 4) holds `roots` (decks the user
put on it with Sync, each with its subdecks, also ones made later in Anki) and
`excluded` (subdecks of a root deleted on the reader). A deck is on the reader
when its nearest ancestor-or-self in roots + excluded is a root. Decks deleted on
the reader since the export are `X` lines in the logs of that export. Decks gone
from Anki are simply not there.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from . import fmt


class ReaderDecksError(RuntimeError):
    """The reader's files do not say which decks it has: stop rather than guess."""


@dataclass
class ReaderDecks:
    roots: list[int] = field(default_factory=list)
    excluded: list[int] = field(default_factory=list)
    # The reader holds another collection's export: its decks are not this one's.
    other_collection: bool = False


def _names(col) -> dict[int, str]:
    return {d.id: d.name for d in col.decks.all_names_and_ids()}


def under(name: str, top: str) -> bool:
    """Deck `name` is `top` or one of its subdecks."""
    return name == top or name.startswith(top + "::")


def nearest(col_names: dict[int, str], did: int, roots: list[int], excluded: list[int]) -> str | None:
    """'root', 'excluded' or None: the nearest marked deck at or above `did`."""
    name = col_names.get(did)
    if name is None:
        return None
    best, kind = -1, None
    for marks, k in ((roots, "root"), (excluded, "excluded")):
        for m in marks:
            mname = col_names.get(m)
            if mname is not None and under(name, mname) and len(mname) > best:
                best, kind = len(mname), k
    return kind


def included(col, roots: list[int], excluded: list[int]) -> list[int]:
    """The decks on the reader, in Anki's tree order (filtered decks never)."""
    names = _names(col)
    out = [d for d in names if nearest(names, d, roots, excluded) == "root" and not col.decks.get(d).get("dyn")]
    return sorted(out, key=lambda i: [p.lower() for p in names[i].split("::")])


def _unmark_subtree(names: dict[int, str], rd: ReaderDecks, did: int) -> None:
    """Drops the marks at or below `did`, and those of decks gone from Anki."""
    top = names[did]
    rd.roots, rd.excluded = ([m for m in marks if m in names and not under(names[m], top)]
                             for marks in (rd.roots, rd.excluded))


def add(col, rd: ReaderDecks, did: int) -> None:
    """Puts `did` (with its subdecks) on the reader."""
    names = _names(col)
    _unmark_subtree(names, rd, did)
    if nearest(names, did, rd.roots, rd.excluded) != "root":
        rd.roots.append(did)


def remove(col, rd: ReaderDecks, did: int) -> None:
    """Takes `did` (with its subdecks) off the reader, as deleting it there does."""
    names = _names(col)
    if did not in names:
        return
    _unmark_subtree(names, rd, did)
    if nearest(names, did, rd.roots, rd.excluded) == "root":
        rd.excluded.append(did)


def logs_of(sd_root: str, export_id: str) -> list[str]:
    """reviews.log and the merged logs of this export (a sync can stop after
    renaming the log, before the new export reaches the reader)."""
    d = os.path.join(sd_root, fmt.SD_DIR)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = sorted(n for n in names if n.startswith(f"reviews.merged-{export_id}-") and n.endswith(".log"))
    if "reviews.log" in names:
        out.append("reviews.log")
    return [os.path.join(d, n) for n in out]


def deleted_deck_indices(sd_root: str, export_id: str) -> list[int]:
    """export.json deck indexes deleted on the reader (`X,export_id,seq,deck_index,ms`)."""
    out: list[int] = []
    for path in logs_of(sd_root, export_id):
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                p = line.strip().split(",")
                if len(p) == 5 and p[0] == "X" and p[1] == export_id and p[3].isdigit():
                    out.append(int(p[3]))
    return out


def deleted_subtree(export: dict, indices: list[int]) -> set[int]:
    """The export.json deck indexes under the deleted ones (a deck goes with its subdecks)."""
    decks = export.get("decks", [])
    tops = [decks[i]["name"] for i in indices if 0 <= i < len(decks)]
    return {i for i, d in enumerate(decks) if any(under(d["name"], t) for t in tops)}


def card_decks(export: dict, cids_in_order: list[str]) -> dict[int, int]:
    """card id -> export.json deck index, from the snapshot's cards (in export order)."""
    out: dict[int, int] = {}
    for di, d in enumerate(export.get("decks", [])):
        for i in range(d.get("first", 0), d.get("first", 0) + d.get("count", 0)):
            if i < len(cids_in_order):
                out[int(cids_in_order[i])] = di
    return out


def gone_on_reader(export: dict, indices: list[int]) -> set[int]:
    """The export.json deck indexes the reader no longer shows: the deleted decks with
    their subdecks, and (as the reader hides them) decks without cards of their own
    whose subdecks are all gone."""
    decks = export.get("decks", [])
    gone = deleted_subtree(export, indices)
    for i in range(len(decks) - 1, -1, -1):  # deepest first, as the reader does
        below = [j for j, d in enumerate(decks) if d["name"].startswith(decks[i]["name"] + "::")]
        if decks[i].get("count", 0) == 0 and below and all(j in gone for j in below):
            gone.add(i)
    return gone


def read(col, sd_root: str, chosen_before: list[int] | None = None) -> ReaderDecks:
    """The decks on the reader whose files are under `sd_root`. `chosen_before`:
    the decks the X4ProAnki 1.3.1 Export last chose on this computer (for its exports, which
    did not record the choice)."""
    d = os.path.join(sd_root, fmt.SD_DIR)
    path = os.path.join(d, "export.json")
    if not os.path.exists(path):
        if os.path.exists(os.path.join(d, "cards.bin")):
            # Cards without their list: a transfer that did not finish (on Wi-Fi the add-on
            # finishes it). Going on would take the reader's decks off it.
            raise ReaderDecksError(f"The reader has cards but no {fmt.SD_DIR}/export.json (a transfer that did not "
                                   "finish?). Sync over Wi-Fi from the computer that sent them, or copy the folder "
                                   "back from a backup.")
        return ReaderDecks()
    try:
        with open(path, encoding="utf-8") as f:
            export = json.load(f)
    except (OSError, ValueError) as e:
        raise ReaderDecksError(f"The reader's {fmt.SD_DIR}/export.json cannot be read ({e}), so which decks it has "
                               "is unknown. Nothing was changed.") from e
    rd = ReaderDecks()
    if export.get("collection") and export["collection"] != fmt.collection_id(col):
        rd.other_collection = True
        return rd
    names = _names(col)
    decks = export.get("decks", [])
    if "roots" in export:
        rd.roots = [i for i in export["roots"] if i in names]
        rd.excluded = [i for i in export.get("excluded", []) if i in names]
        ids = [d.get("id") for d in decks]
    else:
        # X4ProAnki 1.3.1: the decks chosen on this computer, else each deck with cards (so a
        # sibling nobody chose never comes in).
        by_name = {v: k for k, v in names.items()}
        ids = [by_name.get(d["name"]) for d in decks]
        rd.roots = [i for i in (chosen_before or []) if i in names] or \
            [i for i, d in zip(ids, decks) if i and d.get("count", 0) > 0]
    for di in sorted(gone_on_reader(export, deleted_deck_indices(sd_root, export.get("export_id", "")))):
        if 0 <= di < len(ids) and ids[di] in names:
            remove(col, rd, ids[di])
    return rd
