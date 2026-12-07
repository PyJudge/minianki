"""Merge the reader's reviews.log into the collection (docs/DESIGN.md section 6).

Anki's own sync rule, with the export as the last sync:
1. entries already merged (by export id and seq) are skipped;
2. the reader's reviews are always added to the review history;
3. card not changed in Anki since the export (or last merge) -> the reader's state;
4. card changed on both sides -> the side with the later modification time wins;
5. notes deleted on the reader are deleted in Anki after their reviews are added.
Then the add-on exports again when Anki has something new for the reader
(exporter.export_needed), so the reader gets Anki's side.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from . import akffi, fmt, readerdecks

CONFIG_KEY = "x3anki_merged"


@dataclass
class LogEntry:
    seq: int
    cid: int
    rating: int
    answered_ms: int
    taken_ms: int
    card: akffi.AkCard
    revlog: tuple[int, int, int, int, int]  # ivl, lastIvl, factor, type, leeched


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
    notes: list[str] = field(default_factory=list)


@dataclass
class _Planned:
    """What the merge does with one card of the reader's log."""
    cid: int
    kind: str  # "apply": the reader's card wins; "history": Anki's; "gone": deleted in Anki
    rows: list  # the reader's reviews, for the revlog
    leeched: bool = False
    final: object = None  # apply: the reader's card after its last answer (None: only its flag changed)
    flag: int | None = None  # apply: the flag the card ends with
    did: int | None = None  # apply: the reader's deck (as exported), if it still exists
    mtime: int | None = None  # apply: the reader's last answer time
    flag_logged: bool = False  # apply: the log changed the flag


@dataclass
class FlagEntry:
    seq: int
    cid: int
    marked: bool
    ms: int | None = None  # None: written by older firmware (no time)


@dataclass
class DeleteEntry:
    seq: int
    nid: int
    ms: int


class NewerLogError(RuntimeError):
    pass


class MergeWriteError(RuntimeError):
    """Writing to the collection failed part-way: it may be partly changed."""


KNOWN_RECORDS = {"A": (26,), "F": (5, 6), "D": (5,), "U": (3,), "X": (5,)}  # record type -> field counts


def parse_log(text: str, with_flags: bool = False, bad_lines: list | None = None):
    """Returns (export_id, answers with undone ones removed[, flag changes, note
    deletions not undone]). Unreadable lines (a damaged card) are skipped and
    appended to `bad_lines`."""
    entries: dict[int, LogEntry] = {}
    flags: list[FlagEntry] = []
    deletes: dict[int, DeleteEntry] = {}
    export_id = ""
    for line in text.splitlines():
        p = line.strip().split(",")
        if p == [""]:
            continue
        try:
            export_id = _parse_line(p, entries, flags, deletes) or export_id
        except (ValueError, IndexError):
            if bad_lines is not None:
                bad_lines.append(line)
    answers = _drop_lost_answers(entries)
    dels = [deletes[k] for k in sorted(deletes)]
    if with_flags:
        return export_id, answers, flags, dels
    return export_id, answers + flags + dels  # truthy when anything is pending


def _parse_line(p: list[str], entries: dict, flags: list, deletes: dict) -> str | None:
    """One log line into `entries`/`flags`/`deletes`; returns its export id, if any."""
    kind = p[0]
    if kind in KNOWN_RECORDS and len(p) not in KNOWN_RECORDS[kind]:
        raise ValueError("damaged line")  # cut short by a power loss, or joined to the next
    if kind == "U":  # undoes the answer or note deletion logged with that seq
        entries.pop(int(p[2]), None)
        deletes.pop(int(p[2]), None)
        return None
    if kind == "X":  # a deck deleted on the reader: readerdecks.py reads these
        int(p[3])
        return p[1]
    if kind == "D":
        deletes[int(p[2])] = DeleteEntry(int(p[2]), int(p[3]), int(p[4]))
        return p[1]
    if kind == "F":
        flags.append(FlagEntry(int(p[2]), int(p[3]), p[4] == "1", int(p[5]) if len(p) == 6 else None))
        return p[1]
    if kind != "A":
        # A record type this add-on does not know, written by newer firmware: stop
        # rather than merge without it (a damaged line has no such shape).
        if kind not in KNOWN_RECORDS and len(kind) == 1 and kind.isupper() and len(p) >= 3 and len(p[1]) == 16 \
                and p[2].isdigit():
            raise NewerLogError(f"The reader's log has '{kind}' records this add-on does not know. "
                                "Update the add-on, then sync again.")
        return None
    a = akffi.AkCard()
    a.id = int(p[3])
    (a.ctype, a.queue, a.due, a.interval, a.ease_factor, a.reps, a.lapses, a.remaining_steps) = map(int, p[7:15])
    op, s, d, dr, dc, lrt = (None if v == "-" else conv(v)
                             for v, conv in zip(p[15:21], (int, float, float, float, float, int)))
    if s is not None and d is not None:
        a.has_memory_state, a.stability, a.difficulty = 1, s, d
    for name, v in zip(fmt.OPTIONAL_FIELDS, (op, dr, dc, lrt)):
        fmt.set_optional(a, name, v)
    seq = int(p[2])
    entries[seq] = LogEntry(seq, a.id, int(p[4]), int(p[5]), int(p[6]), a, tuple(map(int, p[21:26])))
    return p[1]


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


def _reader_rows(ents: list[LogEntry]) -> list[tuple]:
    return [(e.answered_ms, e.rating, *e.revlog[:3], e.taken_ms, e.revlog[3]) for e in ents]


def _insert_revlog(col, cid: int, at_ms: int, ease: int, ivl: int, last_ivl: int, factor: int, taken: int,
                   kind: int) -> None:
    # As Anki's sync adds revlog rows (rslib/src/storage/revlog/add.sql, uniquify off):
    # a row whose id is already there is ignored.
    col.db.execute(
        "insert or ignore into revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
        "values (?,?,?,?,?,?,?,?,?)", at_ms, cid, col.usn(), ease, ivl, last_ivl, factor, taken, kind)


def _last_seq(log_path: str) -> int:
    """The highest seq of any line in the log (0 when none)."""
    best = 0
    with open(log_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            p = line.split(",")
            if len(p) >= 3 and p[2].strip().isdigit():
                best = max(best, int(p[2]))
    return best


def merged_seq(col, export_id: str | None) -> int:
    """The last log seq of this export already merged into this collection: log
    entries up to it are skipped by Sync and are not pending."""
    return ((col.get_config(CONFIG_KEY, {}) or {}).get(export_id) or {}).get("seq", 0)


def pending_count(col, sd_root: str) -> int:
    """Reviews, flag changes and note deletions in the reader's log not yet in this collection."""
    log_path = os.path.join(sd_root, fmt.SD_DIR, "reviews.log")
    if not os.path.exists(log_path):
        return 0
    with open(log_path, encoding="utf-8", errors="replace") as f:
        export_id, pending = parse_log(f.read())
    done = merged_seq(col, export_id)
    return sum(e.seq > done for e in pending)


def _snapshot_from_reader(sd_root: str, export_id: str) -> dict:
    """The export's snapshot rebuilt from the reader's export.json and cards.bin,
    for when the one kept on this computer is gone (Anki deletes user_files with
    the add-on). The reader rewrites a card's record only when it is answered
    (new state, mtime = answer time); flags and deletions leave state and mtime
    as exported. For an answered card the reader's state comes from the log and
    the merge rule gives the same result with either base mod, except when Anki
    changed the card in the very second of the reader's last answer."""
    d = os.path.join(sd_root, fmt.SD_DIR)
    try:
        with open(os.path.join(d, "export.json"), encoding="utf-8") as f:
            export = json.load(f)
        with open(os.path.join(d, "cards.bin"), "rb") as f:
            raw = f.read()
    except (OSError, ValueError) as e:
        raise RuntimeError(f"Export {export_id} was not made from this profile (no snapshot), and the "
                           f"reader's card file could not be read ({e}).") from e
    if (export.get("export_id") != export_id or export.get("version") not in fmt.READABLE_VERSIONS
            or len(raw) % fmt.RECORD_SIZE):
        raise RuntimeError(f"Export {export_id} was not made from this profile (no snapshot), and the "
                           "reader's card file belongs to another export.")
    cards = {}
    for i in range(0, len(raw), fmt.RECORD_SIZE):
        rec = raw[i:i + fmt.RECORD_SIZE]
        a = fmt.akcard_from_bytes(rec)
        mtime = fmt.RECORD_TAIL.unpack(rec[-fmt.RECORD_TAIL.size:])[4]
        cards[str(a.id)] = {"mod": mtime, "rec": fmt.akcard_bytes(a).hex()}
    return {"export": export, "cards": cards}


def _unburied_queue(a) -> int:
    """The queue a card exported buried (-2, -3) is answered from: the reader shows it
    only after unburying it on a later day, as Anki does at the day rollover
    (rslib scheduler/filtered/card.rs restore_queue_from_type)."""
    if a.queue not in (-2, -3):
        return a.queue
    if a.ctype in (1, 3):  # learning, relearning: intraday when due is a time
        return 1 if a.due > 1_000_000_000 else 3
    return 0 if a.ctype == 0 else 2  # new; review (as the reader's restoreBuried)


def merge_log(col, sd_root: str, state_dir: str, before_write=None) -> MergeReport:
    """`before_write()` runs once just before the collection is first changed
    (the add-on makes a backup there)."""
    rep = MergeReport()
    log_path = os.path.join(sd_root, fmt.SD_DIR, "reviews.log")
    if not os.path.exists(log_path):
        rep.notes.append("No reviews.log on the SD card.")
        return rep
    bad_lines: list[str] = []
    with open(log_path, encoding="utf-8", errors="replace") as f:
        export_id, entries, flag_entries, delete_entries = parse_log(f.read(), with_flags=True,
                                                                     bad_lines=bad_lines)
    if bad_lines:
        rep.notes.append(f"{len(bad_lines)} damaged lines of the log were skipped.")
    if not entries and not flag_entries and not delete_entries:
        rep.notes.append("No reviews to merge.")
        # Every answer was undone, or only decks were deleted: retire the log so the next
        # export is not blocked, named by its last seq (X and U lines count) so a second
        # such log of the export never replaces the first (its X lines keep decks deleted).
        last = _last_seq(log_path)
        if export_id:  # recorded as merged, as the log's name says (exporter.export_needed compares them)
            merged = col.get_config(CONFIG_KEY, {}) or {}
            st = merged.get(export_id, {"seq": 0})
            if last > st.get("seq", 0):
                merged[export_id] = {**st, "seq": last, "merged_at": int(time.time())}
                col.set_config(CONFIG_KEY, merged)
        os.replace(log_path, os.path.join(sd_root, fmt.SD_DIR, f"reviews.merged-{export_id or 'empty'}-{last}.log"))
        return rep
    snap_path = os.path.join(state_dir, "exports", export_id + ".json")
    if os.path.exists(snap_path):
        with open(snap_path, encoding="utf-8") as f:
            snap = json.load(f)
    else:
        snap = _snapshot_from_reader(sd_root, export_id)
        if "collection" not in snap["export"]:
            # Exported before X4ProAnki 1.3.1 wrote the collection id: this profile must at
            # least hold some of the exported cards.
            ids = [int(c) for c in snap["cards"]]
            if not any(col.db.scalar(f"select 1 from cards where id in ({','.join(map(str, ids[i:i + 500]))})")
                       for i in range(0, len(ids), 500)):
                raise RuntimeError(f"Export {export_id} was not made from this profile: none of its cards are here.")
        rep.notes.append("This computer had no record of the export (removing the add-on deletes it); "
                         "the reader's card file was used instead.")
    export, snap_cards = snap["export"], snap["cards"]
    if "collection" in export and export["collection"] != fmt.collection_id(col):
        raise RuntimeError(f"Export {export_id} was made from another Anki profile (collection). Open that "
                           "profile and sync again; if it is this collection on another computer, sync AnkiWeb first.")
    # Decks deleted on the reader take their reviews, flags and note deletions not
    # yet in Anki with them (the reader said so before deleting).
    log_seq = max([e.seq for e in entries] + [fe.seq for fe in flag_entries] + [de.seq for de in delete_entries])
    gone = readerdecks.deleted_subtree(export, readerdecks.deleted_deck_indices(sd_root, export_id))
    if gone:
        deck_of = readerdecks.card_decks(export, list(snap_cards))
        entries = [e for e in entries if deck_of.get(e.cid) not in gone]
        flag_entries = [fe for fe in flag_entries if deck_of.get(fe.cid) not in gone]
        delete_entries = [de for de in delete_entries if not any(
            deck_of.get(c) in gone for c in col.db.list("select id from cards where nid = ?", de.nid))]
    merged = col.get_config(CONFIG_KEY, {}) or {}
    # Missing parts (a state trimmed by exporter.forget_old_exports) start empty. "cards"
    # (the per-card states of add-ons before 1.0.1) is no longer read: dropped.
    state = {"seq": 0, "mods": {}, "flags": {}, **merged.get(export_id, {})}
    state.pop("cards", None)
    state["log_seq"] = log_seq  # the whole log's last seq, written as merged by _write
    done_seq = merged_seq(col, export_id)
    # Studied today, as Anki counts an answer (rslib/src/scheduler/answering/mod.rs
    # update_deck_stats_from_answer): answered from the new queue = a new card, from
    # the review or day-learn queue = a review. The queue an answer started from is
    # the one the reader's previous answer left: earlier in this log, else as kept
    # by the last merge of this export ("rq"; the reader starts a new log after a
    # merge), else as exported. With a snapshot rebuilt from the reader, cards.bin
    # already holds the last answer: a best guess then.
    day_start_ms = (col.sched.day_cutoff - 86400) * 1000
    reader_queue: dict[int, int | None] = {}
    answered_from: dict[int, list[tuple[int | None, int, int]]] = {}  # cid -> [(queue, taken_ms, at_ms)] today
    by_card: dict[int, list[LogEntry]] = {}
    for e in entries:
        if e.cid not in reader_queue:
            rec = snap_cards.get(str(e.cid))
            reader_queue[e.cid] = state.get("rq", {}).get(str(e.cid), (
                _unburied_queue(fmt.akcard_from_bytes(bytes.fromhex(rec["rec"]))) if rec else None))
        if e.seq <= done_seq:
            rep.skipped_already_merged += 1
        else:
            by_card.setdefault(e.cid, []).append(e)
            if e.answered_ms >= day_start_ms:
                answered_from.setdefault(e.cid, []).append((reader_queue[e.cid], e.taken_ms, e.answered_ms))
        reader_queue[e.cid] = e.card.queue
    last_flag = {fe.cid: fe for fe in flag_entries if fe.seq > done_seq}

    # Anki's sync rule (rslib/src/sync/collection/chunks.rs, apply_chunk): review
    # history is joined; a card changed on one side only takes that side's state;
    # a card changed on both sides takes the whole card with the later modification
    # time. "Changed in Anki" = its mod or its flag differs from the last export or
    # merge (a flag change leaves mod as it is in Anki). On the reader only an answer
    # sets the card's time.
    plan: list[_Planned] = []
    studied: dict[int, list[int]] = {}  # home deck -> [new, review, ms]
    for cid in list(by_card) + [c for c in last_flag if c not in by_card]:
        ents = by_card.get(cid, [])
        fe = last_flag.get(cid)
        rows = _reader_rows(ents)
        if not col.db.scalar("select 1 from cards where id = ?", cid):
            # Deleted in Anki: its reviews still join the history, as Anki's sync adds
            # revlog rows whatever happened to the card (chunks.rs merge_revlog).
            rep.deleted += 1
            rep.reviews += len(ents)
            plan.append(_Planned(cid, "gone", rows))
            answered_from.pop(cid, None)
            continue
        rep.reviews += len(ents)
        if str(cid) not in snap_cards and str(cid) not in state["mods"]:
            raise RuntimeError(f"Card {cid} is not part of export {export_id}.")
        card = col.get_card(cid)
        known_mod, known_flag = _known(state, snap_cards, cid)
        changed_in_anki = card.mod != known_mod or (known_flag is not None and card.user_flag() != known_flag)
        reader_mtime = max(e.answered_ms for e in ents) // 1000 if ents else None
        leeched = any(e.revlog[4] for e in ents)  # a note change in Anki: tagged whichever card wins
        if not changed_in_anki or (reader_mtime is not None and card.mod < reader_mtime):
            # The reader's whole card wins, as in Anki's sync: its schedule, flag, deck (the
            # reader never moves cards: the exported one) and modification time (its last
            # answer). Only a flag changed: Anki's card is the reader's but for the flag.
            did = snap_cards.get(str(cid), {}).get("did")
            deck = col.decks.get(did, default=False) if did else None
            p = _Planned(cid, "apply", rows, leeched,
                         final=ents[-1].card if ents else None,
                         flag=(1 if fe.marked else 0) if fe is not None else known_flag,
                         did=did if deck and not deck.get("dyn") else None,
                         mtime=reader_mtime, flag_logged=fe is not None)
            home = (p.did if ents else None) or card.odid or card.did
        else:
            p = _Planned(cid, "history", rows, leeched)
            home = card.odid or card.did
        plan.append(p)
        # Counted where the card is after the merge, as Anki counts an answer in the card's deck.
        for queue, taken_ms, _at in answered_from.get(cid, []):
            d = studied.setdefault(home, [0, 0, 0])
            d[0] += queue == 0
            d[1] += queue in (2, 3)
            d[2] += taken_ms

    # Notes deleted on the reader. A deletion wins over changes made in Anki, as a
    # grave does in Anki's sync; only notes with a card in this export are touched.
    delete_nids: list[int] = []
    for de in delete_entries:
        if de.seq <= done_seq or de.nid in delete_nids:
            continue
        cids = col.db.list("select id from cards where nid = ?", de.nid)
        if not cids:  # already gone in Anki: nothing to do
            continue
        if not any(str(c) in snap_cards or str(c) in state["mods"] for c in cids):
            raise RuntimeError(f"Note {de.nid} is not part of export {export_id}.")
        delete_nids.append(de.nid)

    # The reader's queue after its last answer, for the next merge of this export.
    state.setdefault("rq", {}).update({str(c): q for c, q in reader_queue.items() if q is not None})
    if before_write is not None and (plan or delete_nids):
        before_write()
    try:
        _write(col, sd_root, export_id, log_path, plan, delete_nids, merged, state, rep, studied,
               answered_from, snap)
    except Exception as e:
        raise MergeWriteError(str(e)) from e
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


def _known(state: dict, snap_cards: dict, cid: int) -> tuple[int | None, int | None]:
    """(mod, flag) of a card as last exported or merged: what "changed in Anki" compares to."""
    snap_card = snap_cards.get(str(cid), {})
    return state["mods"].get(str(cid), snap_card.get("mod")), state["flags"].get(str(cid), snap_card.get("flag"))


def _remember(col, state: dict, cid: int) -> None:
    """Records the card's mod and flag as merged: not a change made in Anki."""
    card = col.get_card(cid)
    state["mods"][str(cid)] = card.mod
    state["flags"][str(cid)] = card.user_flag()


def _write(col, sd_root, export_id, log_path, plan, delete_nids, merged, state, rep, studied,
           answered_today, snap) -> None:
    snap_cards, known_notes = snap["cards"], snap.get("notes", {})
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
            unchanged = note.mod == state.get("notes", {}).get(str(note.id), known_notes.get(str(note.id)))
            note.add_tag("leech")
            col.update_note(note, skip_undo_entry=True)
            if unchanged:  # the tag alone is no news for the reader; an edit made in Anki still is
                state.setdefault("notes", {})[str(note.id)] = col.db.scalar("select mod from notes where id = ?",
                                                                            note.id)
        if p.kind == "apply":
            if p.final is not None:  # answered on the reader: its schedule, deck and time
                if card.odid:
                    # Moved into a filtered deck after the export: back home with the new schedule.
                    card.did, card.odid, card.odue = card.odid, 0, 0
                    taken_home += 1
                if p.did and card.did != p.did:
                    card.did = p.did  # moved in Anki before the reader's later answer
                    moved += 1
                fmt.apply_akcard_to_card(p.final, card)
                col.update_card(card, skip_undo_entry=True)
            if p.flag is not None and col.get_card(p.cid).user_flag() != p.flag:
                col.set_user_flag_for_cards(p.flag, [p.cid])  # leaves mod as it is, as in Anki
            if p.mtime is not None:
                # The winning card keeps its own modification time, as Anki's sync writes the
                # incoming card as it is (chunks.rs); update_card stamped the time of the merge.
                col.db.execute("update cards set mod = ? where id = ?", p.mtime, p.cid)
            rep.flags += p.flag_logged
            rep.applied += 1
        else:
            rep.revlog_only += 1  # Anki's state is newer: kept as is, as Anki's sync does
            # The reader still has its own state: export_needed() sends Anki's.
            kept = state.setdefault("anki_kept", [])
            if str(p.cid) not in kept:
                kept.append(str(p.cid))
        _remember(col, state, p.cid)

    if taken_home:
        rep.notes.append(f"{taken_home} cards were taken out of filtered decks to get the reader's schedule.")
    if moved:
        rep.notes.append(f"{moved} cards moved to another deck in Anki went back to their deck on the reader "
                         "(answered there later; the later change wins, as in Anki's sync).")

    # The day's counts that Anki's limits subtract (the deck and its parents).
    # Recorded per deck with its parents, as update_stats adds them (rslib decks/stats.rs
    # update_deck_stats), for export_needed() to tell these from counts changed in Anki.
    today = col.sched.today
    added = state.get("studied") if (state.get("studied") or {}).get("day") == today else None
    added = added or {"day": today, "decks": {}}
    for did, (new, review, ms) in studied.items():
        col.sched.update_stats(did, new_delta=new, review_delta=review, milliseconds_delta=ms)
        rep.studied_today += new + review
        for d in [did] + [p["id"] for p in col.decks.parents(did)]:
            n, r = added["decks"].get(str(d), [0, 0])
            added["decks"][str(d)] = [n + new, r + review]
    state["studied"] = added

    # Buried until the next day (BurySched, queue -2). The reader buried these siblings
    # when answering (it hides them today, state.json): a change on the reader's side at
    # that answer's time, so Anki's sync rule applies to each. Changed in Anki later: it
    # keeps Anki's state. Unchanged in Anki: recorded as merged (no news for the reader).
    # Changed in Anki before the answer: buried, and goes back to the reader
    # (export_needed sees its new mod).
    buried = []
    for sid, at in _siblings_to_bury(col, answered_today, set(delete_nids)).items():
        card = col.get_card(sid)
        known_mod, known_flag = _known(state, snap_cards, sid)
        unchanged = card.mod == known_mod and (known_flag is None or card.user_flag() == known_flag)
        if not unchanged and card.mod >= at:
            continue
        col.sched.bury_cards([sid], manual=False)
        col.db.execute("update cards set mod = ? where id = ?", at, sid)  # buried at the answer, as in Anki
        buried.append(sid)
        if unchanged and (str(sid) in snap_cards or str(sid) in state["mods"]):
            _remember(col, state, sid)
    if buried:
        rep.notes.append(f"{len(buried)} sibling cards of notes answered on the reader today are buried until "
                         "tomorrow, as Anki does when answering.")

    # After the reviews, so their history stays in Anki as when deleting while studying.
    if delete_nids:
        col.remove_notes(delete_nids)
        rep.notes_deleted = len(delete_nids)

    state["seq"] = state.pop("log_seq")  # lines of decks deleted on the reader included: done too
    state["merged_at"] = int(time.time())
    merged[export_id] = state
    col.set_config(CONFIG_KEY, merged)
    # Keep the merged log for reference; the next export starts a new one.
    os.replace(log_path, os.path.join(sd_root, fmt.SD_DIR, f"reviews.merged-{export_id}-{state['seq']}.log"))
