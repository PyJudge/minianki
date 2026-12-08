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

from . import fmt, fontgen, readerdecks, readerstate
from .content import convert_side
from .media import MediaWriter, source_hash
from .merger import pending_count


class ExportError(Exception):
    pass


class PendingReviewsError(ExportError):
    """The SD card holds reader reviews that were not merged."""


@dataclass
class ExportReport:
    export_id: str = ""
    decks: int = 0
    cards: int = 0  # on the reader after this export
    converted: int = 0  # of them, converted now (the cards of the decks made again)
    remade: list[int] = field(default_factory=list)  # ids of the decks whose folders were made again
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


def anki_version() -> str:
    """The Anki that renders the cards (a new version may render them differently)."""
    try:
        from anki.buildinfo import version
        return version
    except Exception:  # noqa: BLE001
        return "unknown"


MAX_EXPORT_JSON = 96 * 1024  # what the reader reads (AnkiStore.cpp)
MAX_STATE_JSON = 32 * 1024
# Left free in the state.json an export writes: the reader's own copy is a little longer
# (it adds its firmware version, and counts grow), and it must stay under the limit.
STATE_JSON_ROOM = 256


def _fresh(col) -> None:
    """Brings the collection to the present before it is read: Anki unburies yesterday's
    buried cards when it next builds the deck list (rslib unbury_if_day_rolled_over), and
    its note type cache can lag behind a sync (anki/models.py)."""
    col.sched.deck_due_tree()
    clear = getattr(col.models, "_clear_cache", None)
    if clear:
        clear()


def _settings(col) -> dict:
    """The collection-wide settings export.json carries."""
    return {**fmt.cutoff_json(col), "learn_ahead_secs": col.get_config("collapseTime", 1200),
            # Collection-wide limit options (Deck options > Daily limits)
            "new_ignores_review_limit": bool(col.get_config("newCardsIgnoreReviewLimit", False)),
            "apply_all_parent_limits": bool(col.get_config("applyAllParentLimits", False))}


def _notetype_source(col, mid: int) -> bytes:
    """What a note type gives its cards: templates, styling, field names. Read from the
    collection's tables (the public API's copy can lag, see _fresh). The templates' text
    is in it as it is written, so a field name can be looked for."""
    def raw(v) -> bytes:  # a blob comes from the database as a list of numbers
        return bytes(v) if isinstance(v, (bytes, list, tuple)) else str(v).encode()

    try:
        parts = [raw(col.db.scalar("select config from notetypes where id = ?", mid))]
        for row in col.db.all("select ord, name, config from templates where ntid = ? order by ord", mid) + \
                col.db.all("select ord, name from fields where ntid = ? order by ord", mid):
            parts += [raw(v) for v in row]
        return b"\x1e".join(parts)
    except Exception:  # noqa: BLE001 — a collection without those tables: ask Anki instead
        m = col.models.get(mid) or {}
        return json.dumps([m.get("css"), m.get("tmpls"), [f.get("name") for f in m.get("flds", [])], m.get("type")],
                          sort_keys=True, ensure_ascii=False).encode()


# Anki's special fields whose text is not the note's or the template's (rslib notetype/mod.rs
# SPECIAL_FIELDS): what they show counts as a card's source when a template uses them.
def _shows(src: bytes, field: bytes) -> bool:
    """A template uses the field: {{Tags}}, {{#Tags}}, {{^Tags}}, {{/Tags}}, {{text:Tags}},
    with the spaces Anki allows ({{ Tags }}, {{ # Tags }}: rslib template.rs classify_handle
    trims them), or between the other delimiters (<% Tags %>)."""
    return re.search(rb"(?:\{\{|<%|[#^/:])\s*" + field + rb"\s*(?:\}\}|%>)", src) is not None


def card_sources(col, did: int) -> dict[int, str]:
    """For each card of the deck, a hash of what its text is made from: its note's
    fields, its template and its note type. Tags, the deck's name, the note type's name
    and the card flag count only when a template of the note type shows them."""
    out: dict[int, str] = {}
    types: dict[int, tuple[bytes, bool, bytes, bool]] = {}
    for cid, ord_, flags, mid, flds, tags in col.db.all(
            "select c.id, c.ord, c.flags, n.mid, n.flds, n.tags from cards c join notes n on n.id = c.nid "
            "where c.did = ? and c.odid = 0", did):
        if mid not in types:
            src = _notetype_source(col, mid)
            # {{Deck}} and {{Subdeck}} show the deck's name, {{Type}} the note type's.
            names = (col.decks.name(did).encode() if _shows(src, b"Deck") or _shows(src, b"Subdeck") else b"") + \
                (str(col.db.scalar("select name from notetypes where id = ?", mid)).encode()
                 if _shows(src, b"Type") else b"")
            types[mid] = (hashlib.sha1(src).digest(), _shows(src, b"Tags"), names, _shows(src, b"CardFlag"))
        digest, uses_tags, names, uses_flag = types[mid]
        out[cid] = hashlib.sha1(digest + names + f"\x1e{ord_}\x1e{flds}\x1e{tags if uses_tags else ''}\x1e"
                                f"{flags & 7 if uses_flag else ''}".encode()).hexdigest()[:12]
    return out


def wanted_family(col, dids: list[int]) -> str:
    """The font the cards of these decks are drawn with: the first installed font of the
    most used note type's CSS `.card { font-family }`, else the system's font."""
    counts: Counter[tuple[str, ...]] = Counter()
    if dids:
        for mid, n in col.db.all(f"select n.mid, count() from cards c join notes n on n.id = c.nid where c.odid = 0 "
                                 f"and c.did in ({','.join(map(str, dids))}) group by n.mid"):
            counts[tuple(fontgen.css_families((col.models.get(mid) or {}).get("css", "")))] += n
    for fonts, _ in counts.most_common():
        family = fontgen.installed_family(list(fonts))
        if family:
            return family
    return fontgen.default_family()


@dataclass
class Changes:
    """What Anki has for the reader that the reader does not: why (`reasons`, [] = the
    reader is up to date), and which deck folders are made again."""
    reasons: list[str] = field(default_factory=list)
    full: bool = False  # nothing on the reader is kept
    decks: set[int] = field(default_factory=set)  # decks made again (when not full)
    state: dict | None = None  # the reader's state (readerstate): kept decks are carried from it

    def __bool__(self) -> bool:
        return bool(self.reasons)


def _everything(reason: str) -> Changes:
    return Changes([reason], full=True)


def _json_same(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def compare(col, sd_root: str, state_dir: str, roots: list[int], excluded: list[int],
            device: str = fmt.DEFAULT_DEVICE) -> Changes:
    """Compares the reader as it is now (its export.json and state.json, and this
    computer's record of its cards: readerstate) with Anki as it is now. Anything
    different is a reason to export; the decks whose cards or sources differ are
    the ones made again. When in doubt, it differs. Nothing is changed but this
    computer's record of a flag's colour (see below)."""
    try:
        export = readerstate.reader_export(sd_root)
    except ValueError:
        export = None
    if export is None:
        return _everything("no export of this collection on the reader")
    export_id = export.get("export_id", "")
    if export.get("collection") != fmt.collection_id(col):
        return _everything("the reader holds another collection's export")
    if export.get("version") != fmt.FORMAT_VERSION:
        return _everything("the reader's export is in an older format")
    if export.get("device") != device:
        return _everything("the export was made for another reader model")
    st = readerstate.load(state_dir, export_id)
    if st is None or "sources" not in st:
        return _everything("this computer has no record of the reader's export")
    if st["sources"].get("addon") != converter_id():
        return _everything("the add-on changed since the last export")
    if st["sources"].get("anki") != anki_version():
        return _everything("Anki was updated since the last export")

    _fresh(col)
    ch = Changes(state=st)
    today = col.sched.today
    st["today"] = readerstate.reader_today(sd_root, export_id)
    if sorted(roots) != sorted(export.get("roots", [])) or sorted(excluded) != sorted(export.get("excluded", [])):
        ch.reasons.append("decks added to or deleted from the reader")
    _on_reader, tree, above = _reader_tree(col, roots, excluded)
    decks = export.get("decks", [])
    if [d.get("id") for d in decks] != tree:
        ch.reasons.append("decks added, removed or renamed in Anki")
    else:
        presets = export.get("presets", [])
        # Today's study counts (what the daily limits leave): the reader's (state.json, on
        # its day) against Anki's, which the merge raised by the reader's answers.
        counts = st["today"].get("decks", []) if st["today"].get("day") == today else []
        same_day = export.get("today") == today
        options_changed = counts_changed = False
        for i, (did, d) in enumerate(zip(tree, decks)):
            deck = col.decks.get(did)
            preset = presets[d["preset"]] if 0 <= d.get("preset", -1) < len(presets) else None
            limits = _deck_limits(deck, today)
            exported = {k: d.get(k) for k in limits}
            if not same_day:  # the reader uses "today only" limits on the export's day only
                exported.update(new_limit_today=None, rev_limit_today=None)
            options_changed |= (deck["name"] != d.get("name")
                                or not _json_same(fmt.deck_preset_json(col, deck), preset)
                                or not _json_same(limits, exported))
            on_reader = counts[i] if i < len(counts) else {}
            counts_changed |= [_studied_today(deck, "newToday", today), _studied_today(deck, "revToday", today)] != \
                [on_reader.get("new", 0), on_reader.get("rev", 0)]
        if options_changed:
            ch.reasons.append("deck names or options changed")
        if counts_changed:
            ch.reasons.append("today's study counts changed in Anki")
    settings = _settings(col)
    if not _json_same(settings, {k: export.get(k) for k in settings}):
        ch.reasons.append("collection options changed")

    # Cards, deck by deck: on one side only, or not the same card (schedule, flag, deck,
    # hidden today); then what their text and images are made from.
    view = readerstate.View(st, today)
    media_dir = col.media.dir()
    changed = flagged = gone = added = edited = images = 0
    recoloured = False
    with_cards = [d for d in tree if d not in above]
    for did in with_cards:
        rec = st["decks"].get(str(did))
        if rec is None:
            n = col.db.scalar("select count() from cards where did = ? and odid = 0", did)
            if n:
                ch.decks.add(did)
                added += n
            continue
        here = {cid for cid in rec["cards"] if view.cards.get(str(cid), {}).get("did") == did}
        diff = 0
        for cid, src in card_sources(col, did).items():
            if cid not in here:
                added += 1
                diff += 1
                continue
            here.discard(cid)
            card = col.get_card(cid)
            c = view.cards[str(cid)]
            anki = fmt.reader_card(col, card)[0]
            if not view.same(c, anki, card.user_flag(), card.did):
                only_flag = view.same({**c, "flag": card.user_flag()}, anki, card.user_flag(), card.did)
                flagged += only_flag
                changed += not only_flag
                diff += 1
            elif c["flag"] != card.user_flag():
                # Another colour of a flag that is on: nothing to send (the reader shows on or
                # off), but this sync has seen it. The state takes the colour, so that a flag
                # change made on the reader after this is not taken for a change on both sides.
                c["flag"] = card.user_flag()
                recoloured = True
            if c.get("src") != src:
                edited += 1
                diff += 1
        gone += len(here)
        if diff or here:
            ch.decks.add(did)
        # Images: replaced under the same name, or added since (missing at the export).
        n = sum(1 for name, h in (rec.get("media") or {}).items() if source_hash(media_dir, name) != h)
        if n:
            images += n
            ch.decks.add(did)
    # A deck whose card file the reader did not bring up to its log (merger._behind_log).
    behind = [d for d in st.get("behind", []) if d in with_cards and str(d) in st["decks"]]
    if behind:
        ch.decks.update(behind)
        ch.reasons.append("the reader did not save its last change to its cards (a power cut?)")
    if added or changed:
        ch.reasons.append(f"{added + changed} cards added or changed in Anki")
    if flagged:
        ch.reasons.append(f"{flagged} card flags changed in Anki")
    if gone:
        ch.reasons.append(f"{gone} cards deleted or moved away in Anki")
    if edited:
        ch.reasons.append(f"notes or note types (templates, styling) edited in Anki, for {edited} cards")
    if images:
        ch.reasons.append(f"{images} images changed or added in Anki")
    if (st.get("font") or {}).get("wanted") != wanted_family(col, with_cards):
        ch.reasons.append("the card font changed")
    if recoloured:
        readerstate.save(state_dir, st)
    return ch


def export_needed(col, sd_root: str, state_dir: str, roots: list[int], excluded: list[int],
                  device: str = fmt.DEFAULT_DEVICE) -> list[str]:
    """Why the reader's decks must be exported again after a merge; [] when the reader
    holds everything Anki has for them (compare())."""
    return compare(col, sd_root, state_dir, roots, excluded, device).reasons


# --- writing ------------------------------------------------------------------
# An export is made beside the one on the card (decks/<id>.new, export.json.new,
# state.json.new, .fonts/X3Anki.new) and swapped in by _commit(): export.json is
# removed first and written last, so whatever is on the card with an export.json
# is a whole export whose font, decks and state belong together. The Wi-Fi push
# (wifi.py) follows the same order on the reader.

def _new(path: str) -> str:
    return path + ".new"


def _remove(path: str) -> None:
    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)


def _commit(sd_root: str) -> None:
    """Swaps in the export prepared beside the current one. Safe to run again after
    an interruption (restore_interrupted)."""
    anki = os.path.join(sd_root, fmt.SD_DIR)
    with open(_new(os.path.join(anki, "export.json")), encoding="utf-8") as f:
        export = json.load(f)
    if os.path.exists(os.path.join(anki, "export.json")):
        os.remove(os.path.join(anki, "export.json"))
    decks = os.path.join(anki, fmt.DECKS_DIR)
    os.makedirs(decks, exist_ok=True)
    for name in os.listdir(decks):
        if name.endswith(".new"):
            shutil.rmtree(os.path.join(decks, name[:-4]), ignore_errors=True)
            os.rename(os.path.join(decks, name), os.path.join(decks, name[:-4]))
    keep = {str(d["id"]) for d in export["decks"] if d.get("count")}
    for name in os.listdir(decks):
        if name not in keep:
            _remove(os.path.join(decks, name))
    # Whatever else is there is the old export's: its log (merged, or kept on this
    # computer), its state, files of an older layout. Run again after an interruption,
    # a state.json without a prepared one beside it is already the new one.
    new_state = os.path.exists(_new(os.path.join(anki, "state.json")))
    for name in os.listdir(anki):
        if name not in (fmt.DECKS_DIR, "export.json.new", "state.json.new", fmt.FIRMWARE_FILE) and (
                new_state or name != "state.json"):
            _remove(os.path.join(anki, name))
    font_dir = os.path.join(sd_root, ".fonts", fontgen.FAMILY)
    if os.path.isdir(_new(font_dir)):
        shutil.rmtree(font_dir, ignore_errors=True)
        os.rename(_new(font_dir), font_dir)
    if new_state:
        os.replace(_new(os.path.join(anki, "state.json")), os.path.join(anki, "state.json"))
    with open(os.path.join(sd_root, fmt.LAUNCHER), "w", encoding="utf-8") as f:
        f.write(f"X3Anki export {export['export_id']}\n")
    os.replace(_new(os.path.join(anki, "export.json")), os.path.join(anki, "export.json"))


def restore_interrupted(sd_root: str) -> None:
    """After an export that stopped part-way: when the card's export.json is already
    gone, the swap is finished (the reader could not study meanwhile); otherwise
    what was prepared is dropped and the export on the card stays. Also puts back a
    folder that add-ons before 1.1.0 left as `<name>.old`."""
    anki = os.path.join(sd_root, fmt.SD_DIR)
    font_dir = os.path.join(sd_root, ".fonts", fontgen.FAMILY)
    for target in (anki, font_dir):
        if not os.path.isdir(target) and os.path.isdir(target + ".old"):
            os.rename(target + ".old", target)
    prepared = _new(os.path.join(anki, "export.json"))  # written last: with it, all the rest is prepared
    if os.path.exists(prepared) and not os.path.exists(os.path.join(anki, "export.json")):
        _commit(sd_root)
        return
    for p in (prepared, _new(os.path.join(anki, "state.json"))):
        if os.path.exists(p):
            os.remove(p)
    shutil.rmtree(_new(font_dir), ignore_errors=True)
    shutil.rmtree(os.path.join(anki, "font.tmp"), ignore_errors=True)
    decks = os.path.join(anki, fmt.DECKS_DIR)
    if os.path.isdir(decks):
        for name in os.listdir(decks):
            if name.endswith(".new"):
                shutil.rmtree(os.path.join(decks, name), ignore_errors=True)


def finish_sync(sd_root: str) -> None:
    """A sync that leaves the decks as they are ends by removing the merged log from
    the reader (the Wi-Fi push removes the reader's copy)."""
    path = os.path.join(sd_root, fmt.SD_DIR, "reviews.log")
    if os.path.exists(path):
        os.remove(path)


def _convert_deck(col, did: int, out: str, old: str, width: int, rep: ExportReport, report,
                  stop_if_cancelled=lambda: None) -> dict:
    """Writes the deck's cards.bin, text.bin and images into the new folder `out`
    (images converted before are taken from `old`). Returns its record for the
    reader state (card ids in file order, sources) with each card's state in "_cards"."""
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    if os.path.isdir(old):  # converted images are reused; their .pxc is made again (the reader may have rewritten it)
        for folder, _dirs, names in os.walk(old):
            for name in names:
                if name.endswith(".png") and folder != old:
                    os.makedirs(os.path.join(out, os.path.relpath(folder, old)), exist_ok=True)
                    shutil.copy2(os.path.join(folder, name), os.path.join(out, os.path.relpath(folder, old), name))
    media = MediaWriter(col.media.dir(), out, width)
    # Read before the cards are converted: an edit made meanwhile shows as another hash.
    sources = card_sources(col, did)
    chars: set[str] = set()
    cids, cards = [], {}
    rep.skipped_filtered += col.db.scalar("select count() from cards where odid = ?", did)
    with open(os.path.join(out, "cards.bin"), "wb") as cards_f, open(os.path.join(out, "text.bin"), "wb") as text_f:
        for cid in col.db.list("select id from cards where did = ? and odid = 0 order by due, ord", did):
            if rep.converted % 50 == 0:
                stop_if_cancelled()
                report(f"Converting cards... {rep.converted} done")
            card = col.get_card(cid)
            ak, computed = fmt.reader_card(col, card)
            rep.computed_memory += computed
            render = card.render_output(reload=True)
            q_src, a_src = _fill_type_answers(col, card, render.question_text, render.answer_text)
            q_src, a_src = _draw_occlusions(q_src, media), _draw_occlusions(a_src, media)
            q_html = convert_side(q_src, render.css, media.convert, question=True)
            a_html = convert_side(a_src, render.css, media.convert)
            # The answer below Anki's divider alone: shown instead of the whole
            # answer side when that does not fit on one page (question cut first).
            parts = _RE_ANSWER_HR.split(a_src, maxsplit=1)
            b_html = convert_side(parts[1], render.css, media.convert) if len(parts) == 2 else ""
            chars.update(q_html, a_html, b_html)
            text_off = text_f.tell()
            text_f.write(b"".join(len(x).to_bytes(4, "little") + x for x in
                                  (q_html.encode(), a_html.encode(), b_html.encode())))
            flags = fmt.FLAG_MARKED if card.user_flag() else 0
            # The deck index in the record is not used: the reader knows the deck by its folder.
            cards_f.write(fmt.record_bytes(ak, card.nid, 0, text_off, flags, card.mod, card.ord))
            cids.append(cid)
            cards[str(cid)] = {**readerstate.new_card(ak, card.nid, did, card.user_flag()),
                               "src": sources.get(cid)}
            rep.converted += 1
    media.prune()
    rep.images_missing += media.missing
    rep.image_bytes += media.bytes_written
    return {"cards": cids, "media": media.sources, "chars": "".join(sorted(chars)), "_cards": cards}


def _reader_state_json(col, export: dict, decks: dict, old: dict | None, kept: set[int], cards: dict) -> dict:
    """The state.json an export starts the reader with: Anki's day and today's counts,
    the practice lists (today's Again cards, then the new cards studied today, from
    Anki's history), and from the reader's own state of today what Anki does not
    know: practice progress and buried notes of the decks that stay as they are."""
    today = col.sched.today
    day_start_ms = fmt.day_start_secs(col) * 1000
    before = (old or {}).get("today") or {}
    before = before if before.get("day") == today else {}
    old_index = {d.get("id"): i for i, d in enumerate((old or {}).get("export", {}).get("decks", []))}
    out_decks = []
    for d in export["decks"]:
        did = d["id"]
        deck = col.decks.get(did)
        entry = {"new": _studied_today(deck, "newToday", today), "rev": _studied_today(deck, "revToday", today),
                 "mistakes": []}
        order = {cid: i for i, cid in enumerate(decks.get(str(did), {}).get("cards", []))}
        if order:
            missed = col.db.list(
                "select cid from revlog where ease = 1 and id >= ? and cid in (select id from cards where did = ?) "
                "group by cid order by min(id)", day_start_ms, did)
            # New cards studied today (an answer on a new card: learning, last interval 0)
            # join the mistakes: the reader's practice list ("New and missed").
            new_today = col.db.list(
                "select cid from revlog where type = 0 and lastIvl = 0 and id >= ? "
                "and cid in (select id from cards where did = ?) group by cid order by min(id)", day_start_ms, did)
            entry["mistakes"] = [order[c] for c in dict.fromkeys(missed + new_today)
                                 if c in order and str(c) in cards]
            was = before.get("decks", [])
            i = old_index.get(did, -1)
            done = was[i].get("practiced", []) if did in kept and 0 <= i < len(was) else []
            done = [k for k in done if k in entry["mistakes"]]
            if done:
                entry["practiced"] = done
        out_decks.append(entry)
    state = {"export_id": export["export_id"], "seq": 0, "day": today, "decks": out_decks}
    # A buried note stays buried while it has a card in a deck that stays (that card is
    # hidden by this list alone); a deck made again carries Anki's buried cards in its
    # own records.
    kept_notes = {c["nid"] for c in cards.values() if c["did"] in kept}
    buried = [v for v in before.get("buried", []) if (v >> 3) in kept_notes]
    if buried:
        state["buried"] = buried
    return state


def _dump(obj: dict, limit: int) -> str | None:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return text if len(text.encode()) <= limit else None


def export_decks(col, deck_ids: list[int], sd_root: str, state_dir: str, font_file: str | None = None,
                 discard_pending: bool = False, progress=None, excluded: list[int] = (),
                 device: str = fmt.DEFAULT_DEVICE, changes: Changes | None = None,
                 keep_logs: int = readerstate.KEEP_LOGS, cancelled=lambda: False) -> ExportReport:
    """Writes /anki/*, /.fonts/X3Anki and /Anki.x3anki under sd_root, and the reader
    state under state_dir. `deck_ids` are the reader's roots (each with its
    subdecks) and `excluded` the subdecks deleted on the reader (readerdecks.py);
    no decks at all makes an empty export.

    `changes` (compare()): only its decks are made again; the other deck folders on
    the card stay as they are. Without it every deck is made.
    `font_file` overrides the deck font (testing); normally the font comes from
    the note types' CSS `.card { font-family }`. `discard_pending` exports even
    when the card holds unmerged reviews (their log is kept on this computer).
    `progress(text)` is called now and then with a status line. `device` (a
    fmt.DEVICES id) sets the image width and is written to export.json.
    `cancelled()` is asked before each deck and every few cards: when true, what was
    prepared is dropped (the export on the card stays) and fmt.Cancelled is raised."""
    report = progress or (lambda _text: None)
    rep = ExportReport()
    restore_interrupted(sd_root)
    out_dir = os.path.join(sd_root, fmt.SD_DIR)
    if readerstate.foreign(sd_root):
        # Replacing it would delete someone's own "anki"/"Anki" folder.
        raise ExportError(f"{out_dir} is a folder that this add-on did not write. Choose the top folder of the "
                          f"reader's SD card instead.")
    pending = pending_count(col, sd_root, state_dir, any_collection=discard_pending)
    if pending and not discard_pending:
        raise PendingReviewsError(f"The SD card has {pending} reviews, flag changes or note deletions that are not in "
                                  "Anki yet. Sync first.")
    _fresh(col)
    old = changes.state if changes is not None and not changes.full else None
    today = col.sched.today
    rep.export_id = secrets.token_hex(8)
    roots, excluded = list(deck_ids), list(excluded)
    on_reader, tree, above = _reader_tree(col, roots, excluded)
    names = {d: col.decks.name(d) for d in on_reader}
    rep.deck_names = [names[d] for d in on_reader if not any(names[d].startswith(names[o] + "::")
                                                             for o in on_reader)]  # top decks
    with_cards = [d for d in tree if d not in above]
    decks_dir = os.path.join(out_dir, fmt.DECKS_DIR)
    old_decks = {d.get("id"): d for d in (old or {}).get("export", {}).get("decks", [])}
    kept = {d for d in with_cards if old is not None and d not in changes.decks and str(d) in old["decks"]
            and os.path.isfile(os.path.join(decks_dir, str(d), "cards.bin"))}

    # 1. Beside the export on the card: the decks made again, then the font, export.json, state.json.
    presets: list[dict] = []
    preset_index: dict[str, int] = {}
    decks_json: list[dict] = []
    deck_recs: dict[str, dict] = {}
    cards: dict[str, dict] = {}
    chars: set[str] = set("0123456789 Again Good Flag Unflag Practice")

    def _deck_json(did: int) -> dict:
        """Makes or keeps the deck's folder; returns the deck's entry for export.json."""
        deck = col.decks.get(did)
        preset = fmt.deck_preset_json(col, deck)  # the deck's own desired retention included
        key = json.dumps(preset, sort_keys=True)
        if key not in preset_index:
            preset_index[key] = len(presets)
            presets.append(preset)
        day = today
        if did in kept:
            rec = old["decks"][str(did)]
            cards.update({str(c): old["cards"][str(c)] for c in rec["cards"] if str(c) in old["cards"]})
            day = old_decks.get(did, {}).get("day", old["export"].get("today", today))
        elif did in with_cards:
            rec = _convert_deck(col, did, _new(os.path.join(decks_dir, str(did))),
                                os.path.join(decks_dir, str(did)), fmt.DEVICES[device]["width"], rep, report,
                                stop_if_cancelled)
            cards.update(rec.pop("_cards"))
            if rec["cards"]:
                rep.remade.append(did)
        else:
            rec = None  # a parent above the reader's decks goes out without cards
        if rec is not None and rec["cards"]:
            deck_recs[str(did)] = rec
            chars.update(rec["chars"])
        elif rec is not None:  # no cards: no folder
            shutil.rmtree(_new(os.path.join(decks_dir, str(did))), ignore_errors=True)
        # Parent decks without cards of their own stay: the reader shows the tree
        # and studies a parent together with its subdecks.
        chars.update(deck["name"])
        # A limit the deck does not have is left out (the reader reads all of export.json into memory).
        return {"id": did, "name": deck["name"], "preset": preset_index[key],
                "count": len(rec["cards"]) if rec else 0, "day": day,
                **{k: v for k, v in _deck_limits(deck, today).items() if v is not None}}

    def stop_if_cancelled() -> None:
        if cancelled():
            raise fmt.Cancelled()

    try:
        for did in tree:
            stop_if_cancelled()
            decks_json.append(_deck_json(did))
    except fmt.Cancelled:
        restore_interrupted(sd_root)  # drops what was prepared (the deck files are closed by now)
        raise
    rep.decks = len(decks_json)
    rep.cards = sum(d["count"] for d in decks_json)

    # Card font: every character used, drawn by Qt with the most used note type font
    # installed on this computer; characters it lacks are drawn with other installed
    # fonts, as Anki shows them. Made again only when the font or the characters changed.
    wanted = wanted_family(col, with_cards)
    codepoints = {ord(c) for c in chars}
    rep.characters = len(codepoints)
    font_dir = os.path.join(sd_root, ".fonts", fontgen.FAMILY)
    font_key = hashlib.sha1(f"{font_file or wanted}|{sorted(codepoints)}".encode()).hexdigest()
    font = (old or {}).get("font") or {}
    if font.get("key") != font_key or not (os.path.isdir(font_dir) and os.listdir(font_dir)):
        font_tmp = os.path.join(out_dir, "font.tmp")
        shutil.rmtree(font_tmp, ignore_errors=True)
        try:
            made = fontgen.write_family(codepoints, font_tmp, family=wanted, font_file=font_file or None,
                                        progress=report)
        except fontgen.FontFileError as e:
            restore_interrupted(sd_root)
            raise ExportError(str(e)) from e
        os.makedirs(os.path.dirname(font_dir), exist_ok=True)
        shutil.rmtree(_new(font_dir), ignore_errors=True)
        os.rename(os.path.join(font_tmp, ".fonts", fontgen.FAMILY), _new(font_dir))
        shutil.rmtree(font_tmp, ignore_errors=True)
        font = {"key": font_key, "wanted": wanted, "family": made.family, "bytes": made.bytes,
                "borrowed": made.borrowed}
    rep.font_bytes, rep.font_family, rep.font_borrowed = font["bytes"], font["family"], font["borrowed"]

    export = {
        "version": fmt.FORMAT_VERSION,
        "device": device,
        "collection": fmt.collection_id(col, create=True),
        "export_id": rep.export_id,
        "exported_at": int(time.time()),
        "today": today,  # the "today only" limits below are of this day
        **_settings(col),
        "presets": presets,
        "roots": roots,
        "excluded": excluded,
        "decks": decks_json,
    }
    state = _reader_state_json(col, export, deck_recs, old, kept, cards)
    export_text = _dump(export, MAX_EXPORT_JSON)
    # Too long for the reader: without the buried notes (their siblings come back), then
    # without the practice lists, as the reader itself saves it (AnkiStore.cpp saveState).
    state_text = _dump(state, MAX_STATE_JSON - STATE_JSON_ROOM)
    if state_text is None:
        state.pop("buried", None)
        state_text = _dump(state, MAX_STATE_JSON - STATE_JSON_ROOM)
    if state_text is None:
        for d in state["decks"]:
            d["mistakes"] = []
            d.pop("practiced", None)
        state_text = _dump(state, MAX_STATE_JSON - STATE_JSON_ROOM)
    if export_text is None or state_text is None:
        restore_interrupted(sd_root)
        raise ExportError(f"{len(decks_json)} decks are more than the reader can list. Put fewer decks on it "
                          "(delete some on the reader: deck list > Menu > Delete deck).")
    os.makedirs(out_dir, exist_ok=True)
    with open(_new(os.path.join(out_dir, "state.json")), "w", encoding="utf-8") as f:
        f.write(state_text)
    # The reader state of the new export, saved before the swap (restore_interrupted may finish it).
    readerstate.save(state_dir, {
        "export": export, "sources": {"addon": converter_id(), "anki": anki_version()}, "font": font,
        "decks": deck_recs, "cards": cards, "today": state})
    # Last of what is prepared: restore_interrupted finishes a swap only when this file is there.
    with open(_new(os.path.join(out_dir, "export.json")), "w", encoding="utf-8") as f:
        f.write(export_text)

    # 2. Swap it in. Logs still on the card go to this computer first: one that was not
    # merged (another collection's), and those 1.0.x left there.
    report("Writing to the SD card...")
    try:
        before = readerstate.reader_export(sd_root) or {}
    except ValueError:
        before = {}
    if pending:
        with open(os.path.join(out_dir, "reviews.log"), encoding="utf-8", errors="replace") as f:
            readerstate.archive_log(state_dir, before.get("collection"), before.get("export_id", ""), f.read(),
                                    keep_logs, kind="discarded-")
    readerstate.move_legacy_logs(sd_root, state_dir, before.get("export_id"))
    _commit(sd_root)
    return rep
