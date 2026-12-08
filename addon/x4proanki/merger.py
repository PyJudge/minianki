"""Merge the reader's reviews.log into the collection (docs/DESIGN.md section 6).

Anki's own sync rule, with the reader's state at the last sync (readerstate.py)
standing for "the last sync":
1. a review is new when Anki's history does not hold its id (the answer time in
   ms); only new reviews are added, counted for today, bury siblings;
2. card not changed in Anki (Anki's card is the reader's state at the last sync)
   -> the reader's state;
3. card changed on both sides -> the side with the later modification time wins whole;
4. notes deleted on the reader are deleted in Anki after their reviews are added.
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
    studied_today: int = 0  # new cards and reviews added to today's counts in Anki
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


def _day_learn(kind: int, last_ivl: int, prev_ivl: int | None) -> bool:
    """A learning or relearning card (revlog type 0 or 2) was answered from the day-learn
    queue: the answer before it gave the card an interval in days. Anki writes that
    interval as a positive number in that earlier row (`prev_ivl`), and decides the queue
    by the same test (rslib scheduler/answering/learning.rs apply_learning_state). The row
    of the answer itself shows it (`last_ivl` > 0) only when the step is still longer than
    the rest of that day: a 12-hour step that crossed midnight reads as seconds there."""
    return kind in (0, 2) and (last_ivl > 0 or (prev_ivl or 0) > 0)


def _from_queue(e: LogEntry, prev_ivl: int | None = None) -> int | None:
    """The queue an answer started from, as far as the revlog tells (for an answer whose
    card state before it is not known): a new card (learning, last interval 0), a
    review, or a learning card from the day-learn queue (_day_learn; `prev_ivl`: the
    interval the card's answer before this one gave it, when known)."""
    _ivl, last_ivl, _factor, kind, _leech = e.revlog
    if kind == 0 and last_ivl == 0:
        return 0
    if kind == 1:
        return 2
    return 3 if _day_learn(kind, last_ivl, prev_ivl) else 1


def _counted_in_anki(col, cid: int, day_start_ms: int, reader_ids: set[int], known_queue: int | None = None,
                     since_ms: int = 0) -> tuple[bool, bool]:
    """Whether Anki's history of today already holds an answer that counted the card as
    a new card, and one that counted it as a review (answers other than those being
    merged now, `reader_ids`): from the new queue (learning, last interval 0), and from
    the review or day-learn queue. Rows from before the card was last reset by hand today
    (Forget: revlog type 4) do not count: Anki counts the card anew after it.
    `known_queue`, `since_ms`: the card's queue in the reader's state and when that export
    was made; the first answer Anki has since then started from that queue (for a card
    whose earlier answers are not in the history)."""
    new = review = False
    prev_ivl, first_since = None, True
    for rid, kind, ivl, last_ivl in col.db.all("select id, type, ivl, lastIvl from revlog where cid = ? order by id",
                                               cid):
        if rid not in reader_ids:
            if rid >= day_start_ms:
                if kind == 4:
                    new = review = False
                elif kind == 0 and last_ivl == 0:
                    new = True
                elif kind == 1 or _day_learn(kind, last_ivl, prev_ivl) or (
                        kind in (0, 2) and known_queue == 3 and first_since and rid >= since_ms):
                    review = True
            if rid >= since_ms:
                first_since = False
        prev_ivl = ivl
    return new, review


def _buried_in_anki_only(view, known: dict, answered: bool, anki) -> bool:
    """Anki buried the card (by hand, or a sibling was answered there) and the reader's
    side did not: a change made in Anki. Not a change: the reader hides the card too
    (exported buried, or it answered a sibling), or an earlier merge today buried it for
    a sibling answered on the reader ("bury" in the state). A card the reader answered
    (`answered`) was not hidden there, whatever its note's bury list says now: Anki's
    bury is a change, and the later one of the two wins. Yesterday's buried cards are
    unburied by now (Anki does it when the day is asked for: rslib scheduler/service/
    mod.rs sched_timing_today)."""
    if anki.queue not in (-2, -3):
        return False
    return answered or (not view.hidden(known, readerstate.record(known)) and known.get("bury") != view.today)


_SCHEDULE = ("ctype", "queue", "due", "interval", "ease_factor", "reps", "lapses", "remaining_steps")


def _behind_log(st: dict, lines: list[str], export_id: str, read_cards) -> list[int]:
    """The decks whose cards.bin on the reader does not hold the last change its log holds.
    The reader logs a change, then writes the card: a power cut in between leaves the card
    file behind (the reader repairs it when its Anki screen next opens, AnkiStore.cpp
    repairLastWrite; a sync that comes first finds it here). Such a deck must be made
    again: kept as it is, its card would start from the old state next time.
    `read_cards(deck id)`: that deck's cards.bin on the reader, or None."""
    whole = [ln for ln in lines if ln.strip() and not ln.startswith("#")]
    p = whole[-1].strip().split(",") if whole else []
    if len(p) < 3 or p[1] != export_id or st.get("legacy"):
        return []
    cards, files = st.get("cards", {}), {}

    def record(cid: int) -> tuple[int, bytes] | None:
        c = cards.get(str(cid))
        order = st.get("decks", {}).get(str(c["did"]), {}).get("cards", []) if c else []
        if cid not in order:
            return None
        if c["did"] not in files:
            files[c["did"]] = read_cards(c["did"]) or b""
        r = files[c["did"]][order.index(cid) * fmt.RECORD_SIZE:(order.index(cid) + 1) * fmt.RECORD_SIZE]
        return (c["did"], r) if len(r) == fmt.RECORD_SIZE else None

    def flags(r: bytes) -> int:
        return fmt.RECORD_TAIL.unpack(r[-fmt.RECORD_TAIL.size:])[2]

    try:
        kind = _check_line(p)
        if kind == "A":
            want, got = _answer(p, 0).card, record(int(p[3]))
            ok = got is None or all(getattr(fmt.akcard_from_bytes(got[1]), f) == getattr(want, f) for f in _SCHEDULE)
            return [] if ok else [got[0]]
        if kind == "F":
            got = record(int(p[3]))
            return [got[0]] if got and bool(flags(got[1]) & fmt.FLAG_MARKED) != (p[4] == "1") else []
        if kind == "U":  # the undo of a note deletion shows the note's cards again
            p = next((q for q in (ln.strip().split(",") for ln in whole) if q[0] == "D" and len(q) == 5
                      and q[1] == export_id and q[2] == p[2]), None)
            if p is None:
                return []
        if kind in ("D", "U"):
            hidden, behind = kind == "D", set()
            for cid, c in cards.items():
                got = record(int(cid)) if c["nid"] == int(p[3]) else None
                if got and bool(flags(got[1]) & fmt.FLAG_DELETED) != hidden:
                    behind.add(got[0])
            return sorted(behind)
    except Exception:  # noqa: BLE001 — a damaged line, a file that cannot be read: not known to be behind
        pass
    return []


def merge_log(col, sd_root: str, state_dir: str, before_write=None, readd: list[str] = (),
              keep_logs: int = readerstate.KEEP_LOGS, reader_cards=None) -> MergeReport:
    """Merges the reader's reviews.log (the file stays: the sync removes it from the
    reader when it ends). `before_write()` runs once just before the collection is
    first changed (the add-on makes a backup there). `readd`: kept logs whose
    missing reviews are added again (missing_reviews). `reader_cards(deck id)`: that
    deck's cards.bin as the reader has it (Wi-Fi: downloaded); by default the file under
    `sd_root`, unless that folder is a Wi-Fi copy (whose card files are not the reader's)."""
    rep = MergeReport()
    log, st, export = _read_reader(col, sd_root, state_dir)
    if reader_cards is None and not os.path.exists(os.path.join(sd_root, fmt.WIFI_MANIFEST)):
        def reader_cards(did: int) -> bytes | None:
            try:
                with open(os.path.join(sd_root, fmt.SD_DIR, fmt.DECKS_DIR, str(did), "cards.bin"), "rb") as f:
                    return f.read()
            except OSError:
                return None
    if st is not None:
        st["behind"] = _behind_log(st, log.lines, log.export_id, reader_cards) if reader_cards else []
    if log.bad_lines:
        rep.notes.append(f"{len(log.bad_lines)} damaged lines of the log were skipped.")
    if st is None and log:
        rep.notes.append("This computer had no record of the export (removing the add-on deletes it): a card "
                         "changed both in Anki and on the reader takes the later change.")
    not_merged = set(log.other_export) | set(_drop_deleted_decks(col, log, st, export))
    reader_today = readerstate.reader_today(sd_root, log.export_id)
    if st is not None:
        st["today"] = reader_today  # what the reader hides today, for the comparisons below
    view = readerstate.View(st, col.sched.today) if st is not None else None

    # The answers to merge: the reader's log, after those of kept logs the collection lost.
    answers: list[LogEntry] = []
    for path in readd:
        with open(path, encoding="utf-8", errors="replace") as f:
            for e in read_log(f.read()).answers:
                e.based = False
                answers.append(e)
    answers += log.answers
    have = _in_history(col, [e.answered_ms for e in answers])
    reader_ids = {e.answered_ms for e in answers}
    # Studied today, as Anki counts an answer (rslib/src/scheduler/answering/mod.rs
    # update_deck_stats_from_answer): answered from the new queue = a new card, from
    # the review or day-learn queue = a review. The queue an answer started from is
    # the one the reader's previous answer left: earlier in this log, else the
    # reader's state at the last sync.
    day_start_ms = fmt.day_start_secs(col) * 1000
    reader_queue: dict[int, int] = {}
    last_ivl: dict[int, int] = {}  # cid -> the interval its answer before gave it (among these answers)
    answered_from: dict[int, list[tuple[int | None, int, int]]] = {}  # cid -> [(queue, taken_ms, at_ms)] today
    by_card: dict[int, list[LogEntry]] = {}
    seen: set[int] = set()
    started: set[int] = set()  # cards whose answers of the reader's own log have begun
    for e in answers:
        known = view.cards.get(str(e.cid)) if view is not None and e.based else None
        if not e.based:
            prev_ivl = last_ivl[e.cid] if e.cid in last_ivl else col.db.scalar(
                "select ivl from revlog where cid = ? and id < ? order by id desc limit 1", e.cid, e.answered_ms)
            reader_queue[e.cid] = _from_queue(e, prev_ivl)
        elif e.cid not in started:
            # The first answer of the reader's log starts from the reader's state at the last
            # sync, also after answers of a log added again (those are older).
            started.add(e.cid)
            reader_queue[e.cid] = fmt.restored_queue(readerstate.record(known)) if known else _from_queue(e)
        if e.answered_ms in have or e.answered_ms in seen:
            rep.skipped_already_merged += e.based
        else:
            seen.add(e.answered_ms)
            rep.readded += not e.based
            by_card.setdefault(e.cid, []).append(e)
            if e.answered_ms >= day_start_ms:
                answered_from.setdefault(e.cid, []).append((reader_queue[e.cid], e.taken_ms, e.answered_ms))
        reader_queue[e.cid] = e.card.queue
        last_ivl[e.cid] = e.revlog[0]
    # A flag is new when it differs from the reader's flag at the last sync.
    last_flag = {fe.cid: fe for fe in log.flags}
    if view is not None:
        last_flag = {cid: fe for cid, fe in last_flag.items()
                     if str(cid) not in view.cards or bool(view.cards[str(cid)]["flag"]) != fe.marked}

    # Anki's sync rule (rslib/src/sync/collection/chunks.rs, apply_chunk): review
    # history is joined; a card changed on one side only takes that side's state;
    # a card changed on both sides takes the whole card with the later modification
    # time. "Changed in Anki" = Anki's card is not the reader's card of the last
    # sync (schedule, flag, deck, buried). On the reader only an answer sets the
    # card's time.
    plan: list[_Planned] = []
    studied: dict[int, list[int]] = {}  # home deck -> [new, review, ms]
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
            answered_from.pop(cid, None)
            continue
        card = col.get_card(cid)
        known = view.cards.get(str(cid)) if view is not None else None
        if view is not None and known is None and not any(not e.based for e in ents):
            raise RuntimeError(f"Card {cid} is not part of export {log.export_id}.")
        anki = fmt.reader_card(col, col.get_card(cid))[0]
        # The flag's colour counts here (Anki's change of colour is a change in Anki, which
        # wins when the reader only changed the flag); the reader's on or off is compared in
        # the export's comparison.
        changed_in_anki = known is None or bool(card.odid) \
            or not view.same(known, anki, card.user_flag(), card.did, burying=False) \
            or known["flag"] != card.user_flag() \
            or _buried_in_anki_only(view, known, bool(ents), anki)
        reader_mtime = max(e.answered_ms for e in ents) // 1000 if ents else None
        leeched = any(e.revlog[4] for e in ents)  # a note change in Anki: tagged whichever card wins
        if not changed_in_anki or (reader_mtime is not None and card.mod < reader_mtime):
            # The reader's whole card wins, as in Anki's sync: its schedule, flag, deck (the
            # reader never moves cards: the exported one) and modification time (its last
            # answer). Only a flag changed: Anki's card is the reader's but for the flag.
            did = known["did"] if known else None
            deck = col.decks.get(did, default=False) if did else None
            # The reader knows a flag as on or off: on is the colour the card had (red if none).
            colour = known["flag"] if known else 0
            flag = ((colour or 1) if fe.marked else 0) if fe is not None else (colour if known and ents else None)
            p = _Planned(cid, "apply", rows, leeched, final=ents[-1].card if ents else None, flag=flag,
                         did=did if deck and not deck.get("dyn") else None, mtime=reader_mtime,
                         flag_logged=fe is not None)
            home = (p.did if ents else None) or card.odid or card.did
        else:
            p = _Planned(cid, "history", rows, leeched)
            home = card.odid or card.did
        plan.append(p)
        # Counted where the card is after the merge, as Anki counts an answer in the card's deck.
        # A card counts once a day as a new card and once as a review, as in one collection:
        # what Anki already counted for it today (the card was studied there too, or its
        # answers came with an earlier sync) is not counted again.
        today_answers = answered_from.get(cid, [])
        as_new, as_review = _counted_in_anki(
            col, cid, day_start_ms, reader_ids, fmt.restored_queue(readerstate.record(known)) if known else None,
            int(export.get("exported_at", 0)) * 1000) if today_answers else (False, False)
        for queue, taken_ms, _at in today_answers:
            d = studied.setdefault(home, [0, 0, 0])
            if queue == 0 and not as_new:
                d[0] += 1
                as_new = True
            elif queue in (2, 3) and not as_review:
                d[1] += 1
                as_review = True
            d[2] += taken_ms

    # Notes deleted on the reader. A deletion wins over changes made in Anki, as a
    # grave does in Anki's sync; only notes with a card in this export are touched.
    delete_nids: list[int] = []
    for de in log.deletes:
        if de.nid in delete_nids:
            continue
        cids = col.db.list("select id from cards where nid = ?", de.nid)
        if not cids:  # already gone in Anki: nothing to do
            continue
        if view is not None and not any(c["nid"] == de.nid for c in view.cards.values()):
            raise RuntimeError(f"Note {de.nid} is not part of export {log.export_id}.")
        delete_nids.append(de.nid)

    legacy = col.get_config(LEGACY_CONFIG_KEY, None) is not None
    if before_write is not None and (plan or delete_nids):
        before_write()
    try:
        _write(col, plan, delete_nids, rep, studied, answered_from, view)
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


# rslib scheduler/bury_and_suspend.rs gather_ord: a card answered from a queue buries
# only siblings in queues gathered after it (exclude_earlier_gathered_queues).
_GATHER_ORD = {1: 0, 4: 0, 3: 1, 2: 2, 0: 3}  # learn/preview, day learn, review, new


def _siblings_to_bury(col, answered_today: dict[int, list[tuple]], skip_notes: set[int]) -> dict[int, int]:
    """Anki's "bury siblings" for the reader's answers of today, as Anki does when
    answering (rslib scheduler/answering/mod.rs maybe_bury_siblings): the deck options'
    bury settings, siblings in the new, review and day-learn queues (storage/card/
    siblings_for_bury.sql). Cards the reader answered are not buried: their answer
    stands; nor notes deleted on the reader. Returns sibling -> the answer time (s)
    that buries it."""
    out: dict[int, int] = {}
    for cid, answers in answered_today.items():
        card = col.get_card(cid)
        if card.nid in skip_notes:
            continue
        conf = col.decks.config_dict_for_deck_id(card.odid or card.did)
        for q, _taken, at_ms in answers:
            order = _GATHER_ORD.get(q)
            if order is None:
                continue
            wanted = ([0] if conf["new"].get("bury") else []) + \
                ([2] if conf["rev"].get("bury") and order <= 2 else []) + \
                ([3] if conf.get("buryInterdayLearning") and order <= 1 else [])
            if wanted:
                for sid in col.db.list(f"select id from cards where nid = ? and id != ? and queue in "
                                       f"({','.join(map(str, wanted))})", card.nid, cid):
                    out[sid] = max(out.get(sid, 0), at_ms // 1000)
    return {sid: at for sid, at in out.items() if sid not in answered_today}


def _write(col, plan, delete_nids, rep, studied, answered_today, view) -> None:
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
            rep.flags += p.flag_logged
            rep.applied += 1
        else:
            rep.revlog_only += 1  # Anki's state is newer: kept as is; exporter.compare() sends it to the reader

    if taken_home:
        rep.notes.append(f"{taken_home} cards were taken out of filtered decks to get the reader's schedule.")
    if moved:
        rep.notes.append(f"{moved} cards moved to another deck in Anki went back to their deck on the reader "
                         "(answered there later; the later change wins, as in Anki's sync).")

    # The day's counts that Anki's limits subtract (the deck and its parents, rslib
    # decks/stats.rs update_deck_stats).
    for did, (new, review, ms) in studied.items():
        col.sched.update_stats(did, new_delta=new, review_delta=review, milliseconds_delta=ms)
        rep.studied_today += new + review

    # Buried until the next day (BurySched, queue -2). The reader buried these siblings
    # when answering (it hides them today, state.json): a change on the reader's side at
    # that answer's time, so Anki's sync rule applies to each. Changed in Anki at that time
    # or later (also unburied there by hand, which leaves the card as it was but for its
    # time): it keeps Anki's state. Otherwise buried, with the answer's time.
    buried = 0
    for sid, at in _siblings_to_bury(col, answered_today, set(delete_nids)).items():
        card = col.get_card(sid)
        known = view.cards.get(str(sid)) if view is not None else None
        if card.mod >= at:
            continue
        col.sched.bury_cards([sid], manual=False)
        col.db.execute("update cards set mod = ? where id = ?", at, sid)  # buried at the answer, as in Anki
        if known is not None:
            known["bury"] = view.today  # the reader's side buried it: not a change made in Anki
        buried += 1
    if buried:
        rep.notes.append(f"{buried} sibling cards of notes answered on the reader today are buried until "
                         "tomorrow, as Anki does when answering.")

    # After the reviews, so their history stays in Anki as when deleting while studying.
    if delete_nids:
        col.remove_notes(delete_nids)
        rep.notes_deleted = len(delete_nids)
