"""Merge the reader's reviews.log into the collection (docs/DESIGN.md section 6).

Anki's own sync, one way (the reader's records always reach Anki), with the reader's
state at the last sync (readerstate.py) standing for "the last sync":
1. reviews are added as Anki adds revlog rows (INSERT OR IGNORE: an id already there is
   skipped);
2. a card the reader changed wins whole unless Anki changed it too, later
   (chunks.rs add_or_update_card_if_newer; "changed in Anki": a new mod or flag colour);
3. today's counts: the deck changed later gives them (changes.rs merge_decks);
4. siblings the reader buried, and notes it deleted (a deletion wins), follow.
Nothing is recorded in the collection. Then exporter.compare() tells which decks
Anki has something new for.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import akffi, fmt, readerstate

LEGACY_CONFIG_KEY = "x3anki_merged"  # the merge record of 1.0.x in the collection config: removed


@dataclass
class LogEntry:
    seq: int
    cid: int
    rating: int
    answered_ms: int
    taken_ms: int
    card: akffi.AkCard
    revlog: tuple[int, int, int, int, int]  # ivl, lastIvl, factor, type, leeched
    line: int = -1  # its line in the log
    based: bool = True  # the answer before it is in the reader state or this log (not a log added again)


@dataclass
class FlagEntry:
    seq: int
    cid: int
    marked: bool
    ms: int | None = None  # None: written by older firmware (no time)
    line: int = -1


@dataclass
class DeleteEntry:
    seq: int
    nid: int
    ms: int
    line: int = -1


@dataclass
class Log:
    """A reviews.log: the lines of one export (`export_id`), undone answers and
    deletions removed."""
    export_id: str = ""
    answers: list[LogEntry] = field(default_factory=list)
    flags: list[FlagEntry] = field(default_factory=list)
    deletes: list[DeleteEntry] = field(default_factory=list)
    deleted_decks: list[int] = field(default_factory=list)  # export.json deck indexes (X lines)
    bad_lines: list[str] = field(default_factory=list)  # unreadable (a damaged card)
    other_export: list[int] = field(default_factory=list)  # line numbers of another export's lines
    lines: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.answers or self.flags or self.deletes)


@dataclass
class MergeReport:
    applied: int = 0
    revlog_only: int = 0
    deleted: int = 0
    notes_deleted: int = 0  # notes deleted on the reader, now deleted in Anki
    skipped_already_merged: int = 0
    studied_today: int = 0  # decks that took the reader's today counts (Anki's deck rule)
    reviews: int = 0
    flags: int = 0
    readded: int = 0  # reviews of kept logs added again (the collection had lost them)
    notes: list[str] = field(default_factory=list)


@dataclass
class _Planned:
    """What the merge does with one card of the reader's log."""
    cid: int
    kind: str  # "apply": the reader's card wins; "history": Anki's; "gone": deleted in Anki
    rows: list  # the reader's new reviews, for the revlog
    leeched: bool = False
    final: object = None  # apply: the reader's card after its last answer (None: only its flag changed)
    flag: int | None = None  # apply: the flag the card ends with (None: as it is)
    did: int | None = None  # apply: the reader's deck (as exported), if it still exists
    mtime: int | None = None  # apply: the reader's last answer time
    flag_logged: bool = False  # apply: the log changed the flag


class NewerLogError(RuntimeError):
    pass


class MergeWriteError(RuntimeError):
    """Writing to the collection failed part-way: it may be partly changed."""


KNOWN_RECORDS = {"A": (26,), "F": (5, 6), "D": (5,), "U": (3,), "X": (5,)}  # record type -> field counts


def read_log(text: str, export_id: str | None = None) -> Log:
    """Parses a reviews.log. Only the lines of `export_id` count (None: the export
    of the log's last line): another export's lines were merged before that
    export was replaced (the reader skips them too)."""
    log = Log(lines=text.splitlines())
    parsed = []
    for n, line in enumerate(log.lines):
        p = line.strip().split(",")
        if p == [""] or line.startswith("#"):
            continue
        try:
            kind = _check_line(p)
            parsed.append((n, p, kind, _answer(p, n) if kind == "A" else None))
        except (ValueError, IndexError):
            log.bad_lines.append(line)
    log.export_id = export_id or next((p[1] for _n, p, _k, _a in reversed(parsed)), "")
    entries: dict[int, LogEntry] = {}
    deletes: dict[int, DeleteEntry] = {}
    for n, p, kind, answer in parsed:
        if p[1] != log.export_id:
            log.other_export.append(n)
        elif kind == "U":  # undoes the answer or note deletion logged with that seq
            entries.pop(int(p[2]), None)
            deletes.pop(int(p[2]), None)
        elif kind == "X":
            log.deleted_decks.append(int(p[3]))
        elif kind == "D":
            deletes[int(p[2])] = DeleteEntry(int(p[2]), int(p[3]), int(p[4]), n)
        elif kind == "F":
            log.flags.append(FlagEntry(int(p[2]), int(p[3]), p[4] == "1", int(p[5]) if len(p) == 6 else None, n))
        else:
            entries[int(p[2])] = answer
    log.answers = _drop_lost_answers(entries)
    log.deletes = [deletes[k] for k in sorted(deletes)]
    return log


def _check_line(p: list[str]) -> str:
    """The record type of a log line; ValueError for a damaged one."""
    kind = p[0]
    if kind in KNOWN_RECORDS:
        if len(p) not in KNOWN_RECORDS[kind]:
            raise ValueError("damaged line")  # cut short by a power loss, or joined to the next
        for v in p[2:5] if kind != "A" else p[2:15] + p[21:26]:
            int(v)
        return kind
    # A record type this add-on does not know, written by newer firmware: stop
    # rather than merge without it (a damaged line has no such shape).
    if len(kind) == 1 and kind.isupper() and len(p) >= 3 and len(p[1]) == 16 and p[2].isdigit():
        raise NewerLogError(f"The reader's log has '{kind}' records this add-on does not know. "
                            "Update the add-on, then sync again.")
    raise ValueError("damaged line")


def _answer(p: list[str], line: int) -> LogEntry:
    a = akffi.AkCard()
    a.id = int(p[3])
    (a.ctype, a.queue, a.due, a.interval, a.ease_factor, a.reps, a.lapses, a.remaining_steps) = map(int, p[7:15])
    op, s, d, dr, dc, lrt = (None if v == "-" else conv(v)
                             for v, conv in zip(p[15:21], (int, float, float, float, float, int)))
    if s is not None and d is not None:
        a.has_memory_state, a.stability, a.difficulty = 1, s, d
    for name, v in zip(fmt.OPTIONAL_FIELDS, (op, dr, dc, lrt)):
        fmt.set_optional(a, name, v)
    return LogEntry(int(p[2]), a.id, int(p[4]), int(p[5]), int(p[6]), a, tuple(map(int, p[21:26])), line)


def _drop_lost_answers(entries: dict) -> list[LogEntry]:
    # Every answer adds 1 to reps. Two answers of a card with the same reps mean
    # the reader lost power after logging the first and before saving the card,
    # then asked it again: only the second one happened.
    answers: list[LogEntry] = []
    last_by_card: dict[int, int] = {}
    for k in sorted(entries):
        e = entries[k]
        i = last_by_card.get(e.cid)
        if i is not None and answers[i] is not None and answers[i].card.reps == e.card.reps:
            answers[i] = None
        last_by_card[e.cid] = len(answers)
        answers.append(e)
    return [e for e in answers if e is not None]


def _in_history(col, ids: list[int]) -> set[int]:
    """Those of the review ids (answer times, ms) that Anki's history holds."""
    have: set[int] = set()
    for i in range(0, len(ids), 500):
        have.update(col.db.list(f"select id from revlog where id in ({','.join(map(str, ids[i:i + 500]))})"))
    return have


def _insert_revlog(col, cid: int, at_ms: int, ease: int, ivl: int, last_ivl: int, factor: int, taken: int,
                   kind: int) -> None:
    # As Anki's sync adds revlog rows (rslib/src/storage/revlog/add.sql, uniquify off):
    # a row whose id is already there is ignored.
    col.db.execute(
        "insert or ignore into revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
        "values (?,?,?,?,?,?,?,?,?)", at_ms, cid, col.usn(), ease, ivl, last_ivl, factor, taken, kind)


def _reader_rows(ents: list[LogEntry]) -> list[tuple]:
    return [(e.answered_ms, e.rating, *e.revlog[:3], e.taken_ms, e.revlog[3]) for e in ents]


def _read_reader(col, sd_root: str, state_dir: str, any_collection: bool = False):
    """The reader's log, its export.json and this computer's state of that export
    (None: no record). Stops on another collection's export (unless `any_collection`)."""
    try:
        export = readerstate.reader_export(sd_root)
    except ValueError:
        export = None  # merging goes by the log and the state kept here
    try:
        with open(os.path.join(sd_root, fmt.SD_DIR, "reviews.log"), encoding="utf-8", errors="replace") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    log = read_log(text, (export or {}).get("export_id"))
    st = readerstate.load(state_dir, log.export_id)
    if st is None and log.export_id:
        st = readerstate.from_legacy(col, state_dir, sd_root, log.export_id, read_log)
    known = (st or {}).get("export") or (export if (export or {}).get("export_id") == log.export_id else None) or {}
    if log and not any_collection and known.get("collection") and known["collection"] != fmt.collection_id(col):
        raise RuntimeError(f"Export {log.export_id} was made from another Anki profile (collection). Open that "
                           "profile and sync again; if it is this collection on another computer, sync AnkiWeb first.")
    if log and st is None and not known.get("collection") and not any_collection:
        # Exported before X4ProAnki 1.3.1 wrote the collection id, and no record here:
        # this profile must at least hold some of the log's cards.
        cids = {e.cid for e in log.answers + log.flags}
        if cids and not any(col.db.scalar("select 1 from cards where id = ?", c) for c in cids):
            raise RuntimeError(f"Export {log.export_id} was not made from this profile: none of its cards are here.")
    return log, st, known


def _drop_deleted_decks(col, log: Log, st: dict | None, export: dict) -> list[int]:
    """Decks deleted on the reader take their reviews, flags and note deletions not
    yet in Anki with them (the reader said so before deleting). Returns the line
    numbers dropped."""
    gone = readerstate.deleted_deck_ids(export, log.deleted_decks)
    if not gone:
        return []
    cards = (st or {}).get("cards", {})

    def deck_of(cid: int):
        if str(cid) in cards:
            return cards[str(cid)]["did"]
        return col.db.scalar("select case when odid then odid else did end from cards where id = ?", cid)

    def note_gone(nid: int) -> bool:
        return any(deck_of(c) in gone for c in col.db.list("select id from cards where nid = ?", nid)) or \
            any(c["nid"] == nid and c["did"] in gone for c in cards.values())

    dropped = [e.line for e in log.answers + log.flags if deck_of(e.cid) in gone] + \
        [de.line for de in log.deletes if note_gone(de.nid)]
    log.answers = [e for e in log.answers if e.line not in dropped]
    log.flags = [fe for fe in log.flags if fe.line not in dropped]
    log.deletes = [de for de in log.deletes if de.line not in dropped]
    return dropped


def pending_count(col, sd_root: str, state_dir: str, any_collection: bool = False) -> int:
    """Reviews, flag changes and note deletions in the reader's log that are not in
    this collection yet (what a merge would still do). `any_collection`: also count
    the log of another collection's export."""
    log, st, export = _read_reader(col, sd_root, state_dir, any_collection)
    _drop_deleted_decks(col, log, st, export)
    have = _in_history(col, [e.answered_ms for e in log.answers])
    # A flag is pending when it is not the reader's flag of the last sync (without that
    # record it cannot be told, and a merge would leave Anki's flag: not counted).
    cards = (st or {}).get("cards", {})
    flags = {fe.cid: fe.marked for fe in log.flags}
    return sum(e.answered_ms not in have for e in log.answers) + \
        sum(1 for cid, on in flags.items() if str(cid) in cards and bool(cards[str(cid)]["flag"]) != on) + \
        sum(1 for de in log.deletes if col.db.scalar("select 1 from notes where id = ?", de.nid))


def missing_reviews(col, state_dir: str) -> tuple[int, list[str]]:
    """Reviews this add-on merged from a reader that Anki's history no longer holds (a
    backup restored, a full download from AnkiWeb): their number and the kept logs
    they are in (readerstate.merged_logs)."""
    n, paths = 0, []
    for path in readerstate.merged_logs(state_dir, fmt.collection_id(col)):
        with open(path, encoding="utf-8", errors="replace") as f:
            try:
                log = read_log(f.read())
            except NewerLogError:
                continue
        have = _in_history(col, [e.answered_ms for e in log.answers])
        lost = sum(e.answered_ms not in have for e in log.answers)
        if lost:
            n += lost
            paths.append(path)
    return n, paths


def _changed_in_anki(known: dict | None, card) -> bool:
    """Anki's card changed since the last sync: the meaning of Anki's "pending sync" (usn),
    which this add-on cannot use (it belongs to AnkiWeb's sync). Every change of a card
    gives it a new modification time but a flag's (rslib card/mod.rs set_card_flag), so:
    another time than the one the last sync left, or another flag colour. Unknown: changed."""
    return known is None or known.get("mod") != card.mod or known["flag"] != card.user_flag()


def _reader_wins(known: dict | None, card, reader_mtime: int) -> bool:
    """Anki's sync rule for a card changed on the reader (rslib sync/collection/chunks.rs
    add_or_update_card_if_newer): it is taken unless Anki's card changed too and is not
    older; a tie keeps Anki's."""
    return not _changed_in_anki(known, card) or card.mod < reader_mtime


def merge_log(col, sd_root: str, state_dir: str, before_write=None, readd: list[str] = (),
              keep_logs: int = readerstate.KEEP_LOGS) -> MergeReport:
    """Merges the reader's reviews.log (the file stays: the sync removes it from the
    reader when it ends). `before_write()` runs once just before the collection is
    first changed (the add-on makes a backup there). `readd`: kept logs whose
    missing reviews are added again (missing_reviews)."""
    rep = MergeReport()
    log, st, export = _read_reader(col, sd_root, state_dir)
    if log.bad_lines:
        rep.notes.append(f"{len(log.bad_lines)} damaged lines of the log were skipped.")
    if st is None and log:
        rep.notes.append("This computer had no record of the export (removing the add-on deletes it): a card "
                         "changed both in Anki and on the reader takes the later change.")
    not_merged = set(log.other_export) | set(_drop_deleted_decks(col, log, st, export))
    reader_today = readerstate.reader_today(sd_root, log.export_id or (export or {}).get("export_id"))
    if st is not None:
        st["today"] = reader_today  # what the reader hides today: its buried siblings
    view = readerstate.View(st, col.sched.today) if st is not None else None

    # The answers to merge: the reader's log, after those of kept logs the collection lost.
    # All the reader recorded comes back: answers, flags and note deletions.
    answers: list[LogEntry] = []
    old_flags: dict[int, FlagEntry] = {}
    old_deletes: list[DeleteEntry] = []
    for path in readd:
        with open(path, encoding="utf-8", errors="replace") as f:
            kept = read_log(f.read())
        for e in kept.answers:
            e.based = False
            answers.append(e)
        old_flags.update({fe.cid: fe for fe in kept.flags})
        old_deletes += kept.deletes
    answers += log.answers
    have = _in_history(col, [e.answered_ms for e in answers])
    by_card: dict[int, list[LogEntry]] = {}
    seen: set[int] = set()
    for e in answers:
        if e.answered_ms in have or e.answered_ms in seen:
            rep.skipped_already_merged += e.based
            continue
        seen.add(e.answered_ms)
        rep.readded += not e.based
        by_card.setdefault(e.cid, []).append(e)
    # A flag is new when it differs from the reader's flag at the last sync.
    last_flag = {fe.cid: fe for fe in log.flags}
    if view is not None:
        last_flag = {cid: fe for cid, fe in last_flag.items()
                     if str(cid) not in view.cards or bool(view.cards[str(cid)]["flag"]) != fe.marked}
    # A kept log's flag that Anki lost with the rollback, if it is still the reader's (a
    # later log, not added again, may have changed it back).
    for cid, fe in old_flags.items():
        anki_flag = col.db.scalar("select flags & 7 from cards where id = ?", cid)
        known = view.cards.get(str(cid)) if view is not None else None
        if (cid not in last_flag and anki_flag is not None and bool(anki_flag) != fe.marked
                and (known is None or bool(known["flag"]) == fe.marked)):
            last_flag[cid] = fe

    # Anki's sync rule (rslib/src/sync/collection/chunks.rs): review history is joined;
    # a card the reader changed takes the reader's card unless Anki's changed later
    # (_reader_wins). On the reader only an answer sets the card's time.
    plan: list[_Planned] = []
    for cid in list(by_card) + [c for c in last_flag if c not in by_card]:
        ents = sorted(by_card.get(cid, []), key=lambda e: e.answered_ms)
        fe = last_flag.get(cid)
        rows = _reader_rows(ents)
        rep.reviews += len(ents)
        if not col.db.scalar("select 1 from cards where id = ?", cid):
            # Deleted in Anki: its reviews still join the history, as Anki's sync adds
            # revlog rows whatever happened to the card (chunks.rs merge_revlog).
            rep.deleted += 1
            plan.append(_Planned(cid, "gone", rows))
            continue
        card = col.get_card(cid)
        known = view.cards.get(str(cid)) if view is not None else None
        # A flag-only change on the reader keeps the card's time (Anki's flags do too). A flag
        # added again from a kept log (Anki rolled back) counts at the time it was set.
        if ents:
            reader_mtime = max(e.answered_ms for e in ents) // 1000
        elif fe is not None and fe is old_flags.get(cid) and fe.ms:
            reader_mtime = fe.ms // 1000
        else:
            reader_mtime = (known or {}).get("mod") or 0
        leeched = any(e.revlog[4] for e in ents)  # a note change in Anki: tagged whichever card wins
        if _reader_wins(known, card, reader_mtime):
            # The reader's whole card wins, as in Anki's sync: its schedule, flag, deck (the
            # reader never moves cards: the exported one) and modification time (its last
            # answer). Only a flag changed: Anki's card is the reader's but for the flag.
            did = known["did"] if known else None
            deck = col.decks.get(did, default=False) if did else None
            # The reader knows a flag as on or off: on is the colour the card had (red if none).
            colour = known["flag"] if known else 0
            flag = ((colour or 1) if fe.marked else 0) if fe is not None else (colour if known and ents else None)
            p = _Planned(cid, "apply", rows, leeched, final=ents[-1].card if ents else None, flag=flag,
                         did=did if deck and not deck.get("dyn") else None, mtime=reader_mtime if ents else None,
                         flag_logged=fe is not None)
        else:
            p = _Planned(cid, "history", rows, leeched)
        plan.append(p)

    # Notes deleted on the reader (this export's lines: the log keeps another export's
    # apart). A deletion wins over changes made in Anki, as a grave does in Anki's sync,
    # also over a note a rollback brought back.
    delete_nids: list[int] = []
    for de in old_deletes + log.deletes:
        if de.nid not in delete_nids and col.db.scalar("select 1 from cards where nid = ?", de.nid):
            delete_nids.append(de.nid)

    legacy = col.get_config(LEGACY_CONFIG_KEY, None) is not None
    if before_write is not None and (plan or delete_nids):
        before_write()
    try:
        _write(col, plan, delete_nids, rep, view, by_card)
        rep.studied_today = _take_deck_counts(col, export or {}, reader_today, by_card, (st or {}).get("cards", {}))
        if legacy:  # nothing is recorded in the collection any more
            col.remove_config(LEGACY_CONFIG_KEY)
    except Exception as e:
        raise MergeWriteError(str(e)) from e

    # The reader's state after this log, for the next comparison; the log is kept here.
    # The collection is written by now: failing to save these is said, not raised (with an
    # old state the comparison finds the reader's decks different and sends them again).
    try:
        if st is not None:
            readerstate.apply_log(st, log, reader_today)
            readerstate.save(state_dir, st)
        if log.lines:
            text = "".join(("#" if n in not_merged else "") + line + "\n" for n, line in enumerate(log.lines))
            readerstate.archive_log(state_dir, export.get("collection") or fmt.collection_id(col), log.export_id,
                                    text, keep_logs)
    except OSError as e:
        rep.notes.append(f"The reviews are in Anki, but this computer could not save its record of the reader "
                         f"or its copy of the log ({e}).")
    if not log and not readd:
        rep.notes.append("No reviews to merge.")
    return rep


def _take_deck_counts(col, export: dict, reader_today: dict, by_card: dict[int, list[LogEntry]],
                      cards: dict) -> int:
    """Today's counts, by Anki's sync rule for decks (rslib sync/collection/changes.rs
    merge_decks): a deck changed on both sides is taken whole from the later one. The
    reader changes a deck when it counts an answer in it or a subdeck (it counts the deck
    and its parents, as Anki: AnkiStore.cpp noteAnswer); for it only today's counts differ.
    `reader_today`: the reader's state.json of this export. Returns how many decks took
    the reader's counts."""
    counts = reader_today.get("decks", [])
    if reader_today.get("day") != col.sched.today or not counts:
        return 0
    where = {d.get("id"): i for i, d in enumerate(export.get("decks", [])) if i < len(counts)}
    changed: dict[int, int] = {}  # deck -> the reader's last answer counted in it (s)
    for cid, ents in by_card.items():
        # The deck the reader counted the answer in: its own (the reader never moves a card).
        home = (cards.get(str(cid)) or {}).get("did") or col.db.scalar(
            "select case when odid then odid else did end from cards where id = ?", cid)
        if home is None or not col.decks.get(home, default=False):
            continue
        at = max(e.answered_ms for e in ents) // 1000
        for did in [home] + [d["id"] for d in col.decks.parents(home)]:
            changed[did] = max(changed.get(did, 0), at)
    taken = 0
    for did, at in changed.items():
        deck = col.decks.get(did, default=False)
        if not deck or deck.get("dyn") or did not in where or deck["mod"] > at:
            continue
        r = counts[where[did]]
        deck["newToday"] = [col.sched.today, int(r.get("new", 0))]
        deck["revToday"] = [col.sched.today, int(r.get("rev", 0))]
        col.decks.save(deck)
        taken += 1
    return taken


def _siblings_to_bury(view, by_card: dict[int, list[LogEntry]], col, skip_notes: set[int]) -> dict[int, int]:
    """The siblings the reader hid today: its state.json "buried" (note, and the kinds its
    answers buried, as Anki buries siblings when answering). Cards it answered stay.
    Returns sibling -> the time (s) of the note's last answer on the reader."""
    if view is None:
        return {}
    last: dict[int, int] = {}
    for cid, ents in by_card.items():
        c = view.cards.get(str(cid))
        at = max((e.answered_ms for e in ents if e.based), default=0) // 1000
        if c is not None and at:
            last[c["nid"]] = max(last.get(c["nid"], 0), at)
    out = {}
    for nid, at in last.items():
        kinds = view.buried.get(nid, 0)
        if kinds and nid not in skip_notes:
            for sid, queue in col.db.all("select id, queue from cards where nid = ?", nid):
                if sid not in by_card and readerstate.BURY_KIND.get(queue, 0) & kinds:
                    out[sid] = at
    return out


def _synced(view, cid: int, col) -> None:
    """Anki's card now holds the reader's card: the time and flag the next merge compares
    with (_changed_in_anki)."""
    known = view.cards.get(str(cid)) if view is not None else None
    if known is not None:
        known["mod"], known["flag"] = col.db.first("select mod, flags & 7 from cards where id = ?", cid)


def _write(col, plan, delete_nids, rep, view, by_card) -> None:
    taken_home = 0
    moved = 0
    for p in plan:
        for row in p.rows:
            _insert_revlog(col, p.cid, *row)
        if p.kind == "gone":
            continue
        card = col.get_card(p.cid)
        if p.leeched:
            note = card.note()
            note.add_tag("leech")
            col.update_note(note, skip_undo_entry=True)
        if p.kind == "apply":
            if p.final is not None:  # answered on the reader: its schedule, deck and time
                if card.odid:
                    # Moved into a filtered deck since the last sync: back home with the new schedule.
                    card.did, card.odid, card.odue = card.odid, 0, 0
                    taken_home += 1
                if p.did and card.did != p.did:
                    card.did = p.did  # moved in Anki before the reader's later answer
                    moved += 1
                fmt.apply_akcard_to_card(p.final, card)
                col.update_card(card, skip_undo_entry=True)
            if p.flag is not None and bool(col.get_card(p.cid).user_flag()) != bool(p.flag):
                col.set_user_flag_for_cards(p.flag, [p.cid])  # leaves mod as it is, as in Anki
            if p.mtime is not None:
                # The winning card keeps its own modification time, as Anki's sync writes the
                # incoming card as it is (chunks.rs); update_card stamped the time of the merge.
                col.db.execute("update cards set mod = ? where id = ?", p.mtime, p.cid)
            _synced(view, p.cid, col)
            rep.flags += p.flag_logged
            rep.applied += 1
        else:
            rep.revlog_only += 1  # Anki's state is newer: kept as is; exporter.compare() sends it to the reader

    if taken_home:
        rep.notes.append(f"{taken_home} cards were taken out of filtered decks to get the reader's schedule.")
    if moved:
        rep.notes.append(f"{moved} cards moved to another deck in Anki went back to their deck on the reader "
                         "(answered there later; the later change wins, as in Anki's sync).")

    # Buried until the next day (BurySched, queue -2). The reader buried these siblings
    # when answering (it hides them today, state.json): a change on the reader's side at
    # that answer's time, so Anki's sync rule applies to each. Changed in Anki at that time
    # or later (also unburied there by hand, which leaves the card as it was but for its
    # time): it keeps Anki's state. Otherwise buried, with the answer's time.
    buried = 0
    for sid, at in _siblings_to_bury(view, by_card, col, set(delete_nids)).items():
        known = view.cards.get(str(sid)) if view is not None else None
        card = col.get_card(sid)
        if not _reader_wins(known, card, at):
            continue
        if known is not None:
            # The reader's whole card goes in, as Anki's sync writes it: its schedule, deck
            # and flag, buried. A change Anki made to it before that answer is replaced.
            fmt.apply_akcard_to_card(readerstate.record(known), card)
            deck = col.decks.get(known["did"], default=False)
            if deck and not deck.get("dyn") and not card.odid:
                card.did = known["did"]
            col.update_card(card, skip_undo_entry=True)
            if card.user_flag() != known["flag"]:
                col.set_user_flag_for_cards(known["flag"], [sid])
        col.sched.bury_cards([sid], manual=False)
        col.db.execute("update cards set mod = ? where id = ?", at, sid)  # buried at the answer, as in Anki
        _synced(view, sid, col)
        buried += 1
    if buried:
        rep.notes.append(f"{buried} sibling cards of notes answered on the reader today are buried until "
                         "tomorrow, as Anki does when answering.")

    # After the reviews, so their history stays in Anki as when deleting while studying.
    if delete_nids:
        col.remove_notes(delete_nids)
        rep.notes_deleted = len(delete_nids)
