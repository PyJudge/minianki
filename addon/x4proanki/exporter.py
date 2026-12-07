"""Export decks to the reader's SD card (layout: docs/DESIGN.md section 3)."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import secrets
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field

from . import fmt, fontgen, readerdecks
from .content import convert_side
from .media import MediaWriter, source_hash
from .merger import CONFIG_KEY, merged_seq, parse_log, pending_count


class ExportError(Exception):
    pass


class PendingReviewsError(ExportError):
    """The SD card holds reader reviews that were not merged."""


@dataclass
class ExportReport:
    export_id: str = ""
    decks: int = 0
    cards: int = 0
    skipped_filtered: int = 0
    computed_memory: int = 0
    images_missing: int = 0
    image_bytes: int = 0
    font_bytes: int = 0
    font_family: str = ""
    font_borrowed: int = 0  # characters the chosen font lacks, drawn with other installed fonts
    characters: int = 0
    deck_names: list[str] = field(default_factory=list)  # the top decks sent (the reader's decks)


_RE_ANSWER_HR = re.compile(r"<hr[^>]*\bid\s*=\s*[\"']?answer\b[^>]*>", re.I)
_RE_TYPE = re.compile(r"\[\[type:(.+?)\]\]")


def _fill_type_answers(col, card, question: str, answer: str) -> tuple[str, str]:
    """Type-in fields: there is no keyboard, so the question drops the box and the
    answer shows the expected text where Anki would show the comparison."""
    note = None

    def expected(m: re.Match) -> str:
        nonlocal note
        name, cloze = m.group(1), False
        while name.startswith(("nc:", "cloze:")):
            cloze = cloze or name.startswith("cloze:")
            name = name.split(":", 1)[1]
        note = note or card.note()
        text = note[name] if name in note else ""
        if cloze:
            text = col.extract_cloze_for_typing(text, card.ord + 1)
        text = html.escape(" ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split()))
        return f'<div style="text-align: center"><b>{text}</b></div>' if text else ""

    return _RE_TYPE.sub("", question), _RE_TYPE.sub(expected, answer)


_RE_IO_SHAPE = re.compile(r'<div\s+class="(cloze|cloze-inactive|cloze-highlight)"([^>]*)>', re.I)
_RE_IO_ATTR = re.compile(r'data-([\w-]+)\s*=\s*"([^"]*)"')
_RE_IO_IMG = re.compile(r'(<div id="image-occlusion-container">\s*<img\b[^>]*?\bsrc\s*=\s*")([^"]+)(")', re.I)
_IO_ATTRS = {"shape", "left", "top", "width", "height", "rx", "ry", "points", "text", "scale", "font-size",
             "angle", "occludeinactive"}


def _draw_occlusions(side: str, media) -> str:
    """Image occlusion: the reviewer draws the masks with a script the reader cannot
    run, so they are drawn into the picture (same shapes and rules as Anki)."""
    m = _RE_IO_IMG.search(side)
    if not m:
        return side
    shapes = []
    for cls, attrs in _RE_IO_SHAPE.findall(side):
        a = {k.lower(): html.unescape(v) for k, v in _RE_IO_ATTR.findall(attrs) if k.lower() in _IO_ATTRS}
        if "font-size" in a:
            a["fs"] = a.pop("font-size")
        role = {"cloze": "active", "cloze-highlight": "highlight"}.get(cls.lower(), "inactive")
        if role == "inactive" and a.get("occludeinactive") != "1":
            continue
        shapes.append((role, tuple(sorted(a.items()))))
    key = media.occlusion(html.unescape(m.group(2)), tuple(shapes))
    return side[:m.start(2)] + html.escape(key) + side[m.end(2):]


def _deck_tree(col, decks: list[int]) -> tuple[list[int], set[int]]:
    """The decks on the reader with the parent decks above them that are not on it
    (in tree order), and those parents. The parents go out without cards: their daily
    limits and today's counts cap the decks below them, as in Anki (with "Apply all
    parent limits"), and the reader lists the tree as Anki does."""
    chosen = set(decks)
    above: set[int] = set()
    for did in decks:
        parts = col.decks.name(did).split("::")
        for k in range(1, len(parts)):
            pid = col.decks.id_for_name("::".join(parts[:k]))
            if pid and pid not in chosen:
                above.add(pid)
    # Tree order (parent, then its subdecks): plain name order would put "A2" between "A" and "A::B".
    tree = sorted(chosen | above, key=lambda i: [part.lower() for part in col.decks.name(i).split("::")])
    return tree, above


def _studied_today(deck: dict, key: str, today: int) -> int:
    v = deck.get(key) or [0, 0]
    return int(v[1]) if int(v[0]) == today else 0


def _deck_limit(deck: dict, key: str) -> int | None:
    """The deck's own limit ("This deck" in Anki's deck options), or None."""
    v = deck.get(key)
    return int(v) if isinstance(v, int) else None


def _deck_limit_today(deck: dict, key: str, today: int) -> int | None:
    """The deck's "Today only" limit when it was set for `today`, else None."""
    v = deck.get(key)
    if isinstance(v, dict) and int(v.get("today", -1)) == today and v.get("limit") is not None:
        return int(v["limit"])
    return None


def _deck_limits(deck: dict, today: int) -> dict:
    # rslib/src/decks/limits.rs current_new_limit / current_review_limit
    return {
        "new_limit": _deck_limit(deck, "newLimit"),
        "rev_limit": _deck_limit(deck, "reviewLimit"),
        "new_limit_today": _deck_limit_today(deck, "newLimitToday", today),
        "rev_limit_today": _deck_limit_today(deck, "reviewLimitToday", today),
    }


def _reader_tree(col, roots: list[int], excluded: list[int]) -> tuple[list[int], list[int], set[int]]:
    """The decks on the reader, then (as _deck_tree) with the parents above them, and those parents.
    A deck with no cards and none below it on the reader is left out: the reader
    hides one whose subdecks were all deleted there, so it would only come back empty."""
    on_reader = readerdecks.included(col, roots, excluded)
    names = {d: col.decks.name(d) for d in on_reader}
    has_cards = {d for d in on_reader if col.db.scalar("select 1 from cards where did = ? and odid = 0", d)}
    on_reader = [d for d in on_reader if any(readerdecks.under(names[c], names[d]) for c in has_cards)]
    tree, above = _deck_tree(col, on_reader)
    return on_reader, tree, above


def converter_id() -> str:
    """Fingerprint of the add-on's code: an export made by other code is made again,
    so a fix in how cards are converted reaches the reader."""
    h = hashlib.sha1(str(fmt.FORMAT_VERSION).encode())
    here = os.path.dirname(os.path.abspath(__file__))
    for name in sorted(n for n in os.listdir(here) if n.endswith(".py")):
        with open(os.path.join(here, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read())
    return h.hexdigest()[:16]


def _note_mods(col, nids: list[int]) -> tuple[dict[str, int], dict[str, int]]:
    """The notes' mods and their note types' mods, keyed by id (str, as in JSON)."""
    notes: dict[str, int] = {}
    mids: dict[int, None] = {}
    for i in range(0, len(nids), 500):
        part = ",".join(map(str, nids[i:i + 500]))
        for nid, mid, mod in col.db.all(f"select id, mid, mod from notes where id in ({part})"):
            notes[str(nid)] = mod
            mids[mid] = None
    # From the collection's notetypes table: col.models keeps a cache that Anki clears only
    # on close, full sync and undo (anki/collection.py), so a note type changed by a normal
    # sync could read as before. The public API stays the fallback.
    try:
        types = dict(col.db.all(f"select id, mtime_secs from notetypes where id in ({','.join(map(str, mids))})")) \
            if mids else {}
    except Exception:  # noqa: BLE001 — a collection without that table: ask Anki instead
        types = {m: (col.models.get(m) or {}).get("mod", 0) for m in mids}
    return notes, {str(m): types.get(m, 0) for m in mids}


KEEP_STATE_DAYS = 30
# Cards a kept export's merge state may record (mod and flag each, in the collection
# config that AnkiWeb syncs) before the decks are exported again to start it anew.
MAX_MERGED_CARDS = 5000


def forget_old_exports(col, keep: str, state_dir: str | None = None) -> None:
    """Merge state of exports not merged for KEEP_STATE_DAYS (replaced on their reader,
    or a reader left unsynced) shrinks to its last seq, which alone keeps reviews from
    being added twice; their snapshot files go too (a merge then reads the reader's
    cards.bin). The state lives in the collection config, which AnkiWeb syncs."""
    old = time.time() - KEEP_STATE_DAYS * 86400
    merged = col.get_config(CONFIG_KEY, {}) or {}
    slim = {eid: {"seq": st.get("seq", 0), "merged_at": st.get("merged_at", 0)}
            for eid, st in merged.items()
            if eid != keep and st.get("merged_at", 0) < old and set(st) - {"seq", "merged_at"}}
    if slim:
        col.set_config(CONFIG_KEY, {**merged, **slim})
    folder = os.path.join(state_dir, "exports") if state_dir else None
    if folder and os.path.isdir(folder):
        for name in os.listdir(folder):
            path, eid = os.path.join(folder, name), name[:-5]
            # Last used: its last merge, else (never merged) when it was exported.
            used = merged[eid].get("merged_at", 0) if eid in merged else os.path.getmtime(path)
            if eid != keep and name.endswith(".json") and used < old:
                os.remove(path)


def state_of(col, export_id: str) -> dict:
    """What the merges of this export recorded (merger.CONFIG_KEY), {} when none."""
    return (col.get_config(CONFIG_KEY, {}) or {}).get(export_id) or {}


def _json_same(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def export_needed(col, sd_root: str, state_dir: str, roots: list[int], excluded: list[int],
                  device: str = fmt.DEFAULT_DEVICE) -> list[str]:
    """Why the reader's decks must be made and sent again after a merge; [] when the
    export on the reader still holds everything Anki has for them. The reader keeps
    its own card states (cards.bin), today's counts (state.json) and the merged logs'
    seq, so after a merge it needs nothing new unless Anki changed something it shows.
    When in doubt, a reason is given (the export is made again)."""
    try:
        with open(os.path.join(sd_root, fmt.SD_DIR, "export.json"), encoding="utf-8") as f:
            export = json.load(f)
    except (OSError, ValueError):
        return ["no export of this collection on the reader"]
    export_id = export.get("export_id", "")
    if export.get("collection") != fmt.collection_id(col):
        return ["the reader holds another collection's export"]
    if export.get("version") != fmt.FORMAT_VERSION:
        return ["the reader's export is in an older format"]
    if export.get("device") != device:
        return ["the export was made for another reader model"]
    try:
        with open(os.path.join(state_dir, "exports", export_id + ".json"), encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError):
        return ["this computer has no record of the reader's export"]
    if snap.get("converter") != converter_id():
        return ["the add-on changed since the last export"]
    # The reader's merged logs name the last seq merged; a collection that knows less was
    # rolled back (a backup restored, a full AnkiWeb download): those reviews are gone
    # from Anki, so Anki's state goes to the reader, as when every sync exported.
    on_reader_seq = max((int(n.rsplit("-", 1)[1][:-4]) for n in map(os.path.basename, readerdecks.logs_of(
        sd_root, export_id)) if n.startswith("reviews.merged-") and n.rsplit("-", 1)[1][:-4].isdigit()), default=0)
    if on_reader_seq > merged_seq(col, export_id):
        return ["Anki has fewer of this export's reviews than the reader (collection restored?)"]

    reasons = []
    if sorted(roots) != sorted(export.get("roots", [])) or sorted(excluded) != sorted(export.get("excluded", [])):
        reasons.append("decks added to or deleted from the reader")
    elif readerdecks.deleted_deck_indices(sd_root, export_id):
        # The reader hides a deck deleted there while this export's logs say so: a deck
        # checked again in the Sync window comes back only with a new export.
        reasons.append("decks deleted on the reader were added again")
    _on_reader, tree, above = _reader_tree(col, roots, excluded)
    decks = export.get("decks", [])
    state = state_of(col, export_id)
    if [d.get("id") for d in decks] != tree:
        reasons.append("decks added, removed or renamed in Anki")
    else:
        today = col.sched.today
        presets = export.get("presets", [])
        # Today's study counts (what the daily limits leave): as exported, plus what merges
        # added (merger: "studied"); otherwise changed in Anki (studied there, Custom study
        # extending a limit). On a new day both start from 0.
        added = state.get("studied") or {}
        added = added.get("decks", {}) if added.get("day") == today else {}
        same_day = export.get("today") == today
        options_changed = counts_changed = False
        for did, d in zip(tree, decks):
            deck = col.decks.get(did)
            preset = presets[d["preset"]] if 0 <= d.get("preset", -1) < len(presets) else None
            limits = _deck_limits(deck, today)
            exported = {k: d.get(k) for k in limits}
            if not same_day:  # the reader uses "today only" limits on the export's day only
                exported.update(new_limit_today=None, rev_limit_today=None)
            options_changed |= (deck["name"] != d.get("name")
                                or not _json_same(fmt.deck_preset_json(col, deck), preset)
                                or not _json_same(limits, exported))
            base = [d.get("new_done", 0), d.get("rev_done", 0)] if same_day else [0, 0]
            plus = added.get(str(did), [0, 0])
            counts_changed |= [_studied_today(deck, "newToday", today), _studied_today(deck, "revToday", today)] != \
                [base[0] + plus[0], base[1] + plus[1]]
        if options_changed:
            reasons.append("deck names or options changed")
        if counts_changed:
            reasons.append("today's study counts changed in Anki")
    settings = {**fmt.cutoff_json(col), "learn_ahead_secs": col.get_config("collapseTime", 1200),
                "new_ignores_review_limit": bool(col.get_config("newCardsIgnoreReviewLimit", False)),
                "apply_all_parent_limits": bool(col.get_config("applyAllParentLimits", False))}
    if not _json_same(settings, {k: export.get(k) for k in settings}):
        reasons.append("collection options changed")

    # Cards: changed in Anki since the export or the last merge (mod), added, or gone
    # other than by a note deleted on the reader.
    if len(state.get("mods", {})) > MAX_MERGED_CARDS:
        reasons.append("many cards merged since the export (its merge record starts again)")
    if state.get("anki_kept"):
        reasons.append(f"{len(state['anki_kept'])} cards changed both in Anki and on the reader (Anki's kept)")
    snap_cards, mods = snap.get("cards", {}), state.get("mods", {})
    with_cards = [d for d in tree if d not in above]
    rows = col.db.all(f"select id, nid, mod, flags from cards where odid = 0 and did in "
                      f"({','.join(map(str, with_cards))})") if with_cards else []
    now = {str(cid) for cid, _nid, _mod, _f in rows}
    changed = sum(1 for cid, _nid, mod, _f in rows
                  if mods.get(str(cid), (snap_cards.get(str(cid)) or {}).get("mod")) != mod)
    # Flags: changed in Anki without touching mod (as Anki does; its sync sends them by usn).
    flags = state.get("flags", {})
    flagged = sum(1 for cid, _nid, _mod, f in rows
                  if (f & 0b111) != flags.get(str(cid), (snap_cards.get(str(cid)) or {}).get("flag", f & 0b111)))
    deleted_here: set[int] = set()
    for path in readerdecks.logs_of(sd_root, export_id):
        with open(path, encoding="utf-8", errors="replace") as f:
            deleted_here.update(de.nid for de in parse_log(f.read(), with_flags=True)[3])
    gone = sum(1 for cid, c in snap_cards.items() if cid not in now and c.get("nid") not in deleted_here)
    if changed:
        reasons.append(f"{changed} cards added or changed in Anki")
    if flagged:
        reasons.append(f"{flagged} card flags changed in Anki")
    if gone:
        reasons.append(f"{gone} cards deleted or moved away in Anki")

    # Notes and note types: their mod differs from the one recorded at the export (or by
    # a merge that tagged a leech). Compared for equality, as for cards: an edit made
    # elsewhere arrives by AnkiWeb with its own, possibly older, mod.
    notes, note_types = _note_mods(col, sorted({nid for _cid, nid, _mod, _f in rows}))
    known_notes = {**snap.get("notes", {}), **state.get("notes", {})}
    edited = sum(1 for nid, mod in notes.items() if known_notes.get(nid) != mod)
    if edited:
        reasons.append(f"{edited} notes added or edited in Anki")
    # Note types of the notes still there (a type whose last note the reader deleted is no news).
    if any(snap.get("notetypes", {}).get(m) != mod for m, mod in note_types.items()):
        reasons.append("note types (templates or styling) edited in Anki")
    # Images: replaced under the same name, or added since (missing at the export).
    media_dir = col.media.dir()
    images = sum(1 for name, h in (snap.get("media") or {}).items() if source_hash(media_dir, name) != h)
    if images:
        reasons.append(f"{images} images changed or added in Anki")
    return reasons


def _last_review_secs(col, cid: int) -> int | None:
    # rslib storage/revlog/time_of_last_review.sql
    v = col.db.scalar(
        "select id / 1000 from revlog where cid = ? and ease between 1 and 4 and (type != 3 or factor != 0) "
        "order by id desc limit 1",
        cid,
    )
    return int(v) if v is not None else None


def _swap_dir(new_dir: str, target: str) -> None:
    """Replaces `target` by `new_dir` so that an interruption leaves either the
    old or the new folder in place (the old one waits as `<target>.old`)."""
    old = target + ".old"
    shutil.rmtree(old, ignore_errors=True)
    if os.path.isdir(target):
        os.rename(target, old)
    os.rename(new_dir, target)
    shutil.rmtree(old, ignore_errors=True)


def restore_interrupted(sd_root: str) -> None:
    """Puts back a folder an interrupted swap left as `<name>.old`."""
    for target in (os.path.join(sd_root, fmt.SD_DIR), os.path.join(sd_root, ".fonts", fontgen.FAMILY)):
        if not os.path.isdir(target) and os.path.isdir(target + ".old"):
            os.rename(target + ".old", target)


def export_decks(col, deck_ids: list[int], sd_root: str, state_dir: str, font_file: str | None = None,
                 discard_pending: bool = False, progress=None, excluded: list[int] = (),
                 device: str = fmt.DEFAULT_DEVICE) -> ExportReport:
    """Writes /anki/*, /.fonts/X3Anki and /Anki.x3anki under sd_root, and the
    merge snapshot under state_dir. `deck_ids` are the reader's roots (each with its
    subdecks) and `excluded` the subdecks deleted on the reader (readerdecks.py);
    no decks at all makes an empty export.

    `font_file` overrides the deck font (testing); normally the font comes from
    the note types' CSS `.card { font-family }`. `discard_pending` exports even
    when the card holds unmerged reviews (kept on the card as reviews.discarded-*).
    `progress(text)` is called now and then with a status line. `device` (a
    fmt.DEVICES id) sets the image width and is written to export.json."""
    from anki.cards import FSRSMemoryState

    report = progress or (lambda _text: None)
    rep = ExportReport()
    restore_interrupted(sd_root)
    out_dir = os.path.join(sd_root, fmt.SD_DIR)
    if os.path.isdir(out_dir) and os.listdir(out_dir) and not any(
            os.path.exists(os.path.join(out_dir, f)) for f in ("export.json", "cards.bin", "reviews.log")):
        # Replacing it would delete someone's own "anki"/"Anki" folder.
        raise ExportError(f"{out_dir} is a folder that this add-on did not write. Choose the top folder of the "
                          f"reader's SD card instead.")
    pending = pending_count(col, sd_root)
    if pending and not discard_pending:
        raise PendingReviewsError(f"The SD card has {pending} reviews, flag changes or note deletions that are not in "
                                  "Anki yet. Sync first.")

    fsrs = bool(col.get_config("fsrs", False))
    today = col.sched.today
    tmp_dir = out_dir + ".tmp"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    os.makedirs(tmp_dir)
    # Reuse converted images from the previous export.
    old_media = os.path.join(out_dir, "media")
    if os.path.isdir(old_media):
        shutil.copytree(old_media, os.path.join(tmp_dir, "media"),
                        ignore=shutil.ignore_patterns("*.pxc"))
    media = MediaWriter(col.media.dir(), os.path.join(tmp_dir, "media"), fmt.DEVICES[device]["width"])

    rep.export_id = secrets.token_hex(8)
    day_start_ms = (col.sched.day_cutoff - 86400) * 1000
    roots, excluded = list(deck_ids), list(excluded)
    on_reader, tree, above = _reader_tree(col, roots, excluded)
    names = {d: col.decks.name(d) for d in on_reader}
    rep.deck_names = [names[d] for d in on_reader if not any(names[d].startswith(names[o] + "::")
                                                             for o in on_reader)]  # top decks
    codepoints: set[int] = set()
    css_fonts: Counter[tuple[str, ...]] = Counter()
    presets: list[dict] = []
    preset_index: dict[str, int] = {}
    decks_json: list[dict] = []
    snapshot: dict[str, dict] = {}
    # Read before the cards are converted: an edit made meanwhile shows as a newer mod.
    with_cards = [d for d in tree if d not in above]
    notes, note_types = _note_mods(col, col.db.list(
        f"select distinct nid from cards where odid = 0 and did in ({','.join(map(str, with_cards))})")
        if with_cards else [])
    index = 0
    with open(os.path.join(tmp_dir, "cards.bin"), "wb") as cards_f, \
            open(os.path.join(tmp_dir, "text.bin"), "wb") as text_f:
        for did in tree:
            deck = col.decks.get(did)
            preset = fmt.deck_preset_json(col, deck)  # the deck's own desired retention included
            key = json.dumps(preset, sort_keys=True)
            if key not in preset_index:
                preset_index[key] = len(presets)
                presets.append(preset)
            cids = []
            if did not in above:  # parents above the reader's decks go out without cards
                rep.skipped_filtered += col.db.scalar("select count() from cards where odid = ?", did)
                cids = col.db.list("select id from cards where did = ? and odid = 0 order by due, ord", did)
            first = index
            index_of: dict[int, int] = {}
            for cid in cids:
                if (index - first) % 50 == 0:
                    report(f"Converting cards... {index} done")
                card = col.get_card(cid)
                if fsrs and card.memory_state is None and card.type != 0:
                    ms = col.compute_memory_state(cid)
                    if ms.stability is not None:
                        card.memory_state = FSRSMemoryState(stability=ms.stability, difficulty=ms.difficulty)
                        rep.computed_memory += 1
                if card.last_review_time is None and card.type != 0:
                    card.last_review_time = _last_review_secs(col, cid)
                ak = fmt.akcard_from_card(card)
                out = card.render_output(reload=True)
                css_fonts[tuple(fontgen.css_families(out.css))] += 1
                q_src, a_src = _fill_type_answers(col, card, out.question_text, out.answer_text)
                q_src, a_src = _draw_occlusions(q_src, media), _draw_occlusions(a_src, media)
                q_html = convert_side(q_src, out.css, media.convert, question=True)
                a_html = convert_side(a_src, out.css, media.convert)
                # The answer below Anki's divider alone: shown instead of the whole
                # answer side when that does not fit on one page (question cut first).
                parts = _RE_ANSWER_HR.split(a_src, maxsplit=1)
                b_html = convert_side(parts[1], out.css, media.convert) if len(parts) == 2 else ""
                codepoints.update(ord(c) for c in q_html + a_html + b_html)
                text_off = text_f.tell()
                text_f.write(b"".join(len(x).to_bytes(4, "little") + x for x in
                                      (q_html.encode(), a_html.encode(), b_html.encode())))
                flags = fmt.FLAG_MARKED if card.user_flag() else 0
                cards_f.write(fmt.record_bytes(ak, card.nid, len(decks_json), text_off, flags, card.mod, card.ord))
                index_of[cid] = index
                snapshot[str(cid)] = {"mod": card.mod, "nid": card.nid, "did": card.did, "flag": card.user_flag(),
                                      "rec": fmt.akcard_bytes(ak).hex()}
                index += 1
            missed = col.db.list(
                "select cid from revlog where ease = 1 and id >= ? and cid in (select id from cards where did = ?) "
                "group by cid order by min(id)", day_start_ms, did)
            # New cards studied today (an answer on a new card: learning, last interval 0)
            # join the mistakes: the reader's practice list ("New and missed").
            new_today = col.db.list(
                "select cid from revlog where type = 0 and lastIvl = 0 and id >= ? "
                "and cid in (select id from cards where did = ?) group by cid order by min(id)",
                day_start_ms, did)
            # Parent decks without cards of their own stay: the reader shows the tree
            # and studies a parent together with its subdecks.
            codepoints.update(ord(c) for c in deck["name"])
            decks_json.append({
                "id": did,
                "name": deck["name"],
                "mistakes": [index_of[c] for c in dict.fromkeys(missed + new_today) if c in index_of],
                "preset": preset_index[key],
                "first": first,
                "count": index - first,
                "new_done": _studied_today(deck, "newToday", today),
                "rev_done": _studied_today(deck, "revToday", today),
                **_deck_limits(deck, today),
            })
    # Card font: every character used, drawn by Qt with the system's fonts.
    codepoints.update(ord(c) for c in "0123456789 Again Good Flag Unflag Practice")
    rep.characters = len(codepoints)
    # Deck font: the most used note type font installed on this computer;
    # characters it lacks are drawn with other installed fonts, as Anki shows them.
    family = None
    for fonts, _ in css_fonts.most_common():
        family = fontgen.installed_family(list(fonts))
        if family:
            break
    # The font is built next to the export and swapped in with it.
    font_tmp = os.path.join(tmp_dir, "font")
    try:
        font = fontgen.write_family(codepoints, font_tmp, family=family, font_file=font_file or None,
                                    progress=report)
    except fontgen.FontFileError as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ExportError(str(e)) from e
    rep.font_bytes, rep.font_family, rep.font_borrowed = font.bytes, font.family, font.borrowed
    rep.decks = len(decks_json)
    rep.cards = index
    media.prune()
    rep.images_missing = media.missing
    rep.image_bytes = media.bytes_written

    exported_at = int(time.time())
    export = {
        "version": fmt.FORMAT_VERSION,
        "device": device,
        "collection": fmt.collection_id(col, create=True),
        "export_id": rep.export_id,
        "exported_at": exported_at,
        "today": today,
        **fmt.cutoff_json(col),
        "learn_ahead_secs": col.get_config("collapseTime", 1200),
        # Collection-wide limit options (Deck options > Daily limits)
        "new_ignores_review_limit": bool(col.get_config("newCardsIgnoreReviewLimit", False)),
        "apply_all_parent_limits": bool(col.get_config("applyAllParentLimits", False)),
        "presets": presets,
        "roots": roots,
        "excluded": excluded,
        "decks": decks_json,
    }
    with open(os.path.join(tmp_dir, "export.json"), "w", encoding="utf-8") as f:
        json.dump(export, f, ensure_ascii=False)

    # Snapshot for merging: card state and mod time as exported. With it, for
    # export_needed(): the notes' and note types' mods (read before converting), the
    # converter that made it and the images used.
    os.makedirs(os.path.join(state_dir, "exports"), exist_ok=True)
    with open(os.path.join(state_dir, "exports", rep.export_id + ".json"), "w", encoding="utf-8") as f:
        json.dump({"export": export, "cards": snapshot, "notes": notes, "notetypes": note_types,
                   "converter": converter_id(), "media": media.sources}, f)
    forget_old_exports(col, rep.export_id, state_dir)

    # Swap in the new export and font. Merged logs are kept (copied, so an
    # interruption still leaves them in the old folder).
    report("Writing to the SD card...")
    if os.path.isdir(out_dir):
        for name in os.listdir(out_dir):
            if name.startswith(("reviews.merged-", "reviews.discarded-")):
                shutil.copy2(os.path.join(out_dir, name), os.path.join(tmp_dir, name))
    if pending:
        shutil.copy2(os.path.join(out_dir, "reviews.log"),
                     os.path.join(tmp_dir, f"reviews.discarded-{exported_at}.log"))
    font_dir = os.path.join(sd_root, ".fonts", fontgen.FAMILY)
    font_new = font_dir + ".new"
    os.makedirs(os.path.dirname(font_dir), exist_ok=True)
    shutil.rmtree(font_new, ignore_errors=True)
    os.rename(os.path.join(font_tmp, ".fonts", fontgen.FAMILY), font_new)
    shutil.rmtree(font_tmp, ignore_errors=True)
    _swap_dir(tmp_dir, out_dir)
    _swap_dir(font_new, font_dir)
    with open(os.path.join(sd_root, fmt.LAUNCHER), "w", encoding="utf-8") as f:
        f.write(f"X3Anki export {rep.export_id}\n")
    return rep
