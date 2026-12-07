"""Deck list counts on the reader against Anki's own deck tree, for daily limits:
preset limits, a deck's own and today-only limits, parent decks, new cards held to
the review limit, and "apply all parent limits".

    python tools/test_limits.py      (Anki oracle venv; needs the X4 Pro simulator built)
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The simulator reads the time in UTC (no time zone is set on it); Anki here must count
# days in the same zone, or the two disagree from the day's start hour to that hour UTC.
os.environ["TZ"] = "UTC"
time.tzset()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from x4proanki.exporter import export_decks  # noqa: E402


def build(col, ignore_review_limit: bool, all_parents: bool) -> list[int]:
    col.set_config("newCardsIgnoreReviewLimit", ignore_review_limit)
    col.set_config("applyAllParentLimits", all_parents)
    today = col.sched.today
    m = col.models.by_name("Basic")

    def preset(name, new, rev):
        conf = col.decks.add_config_returning_id(name)
        c = col.decks.get_config(conf)
        c["new"]["perDay"], c["rev"]["perDay"] = new, rev
        col.decks.update_config(c)
        return conf

    def deck(name, conf, n_new, n_rev, n_interday=0, **limits):
        did = col.decks.id(name)
        d = col.decks.get(did)
        d["conf"] = conf
        d.update(limits)
        col.decks.save(d)
        for i in range(n_new + n_rev + n_interday):
            n = col.new_note(m)
            n["Front"], n["Back"] = f"{name} {i}", "x"
            col.add_note(n, did)
        cids = col.db.list("select id from cards where did = ? order by id", did)
        for cid in cids[n_new:n_new + n_rev]:  # due reviews
            col.db.execute("update cards set type=2, queue=2, due=?, ivl=5, factor=2500 where id=?", today - 1, cid)
        for cid in cids[n_new + n_rev:]:  # interday learning, due
            col.db.execute("update cards set type=1, queue=3, due=?, left=1001 where id=?", today, cid)
        return did

    p_big = preset("big", 20, 50)
    p_small = preset("small", 5, 8)
    ids = [
        deck("P", p_big, 4, 3, newLimit=2),  # binds the subdecks with "apply all parent limits"
        deck("P::C1", p_small, 9, 12, 2),
        deck("P::C2", p_big, 9, 2, newLimit=3),
        deck("P::C2::G", p_small, 7, 1),
        deck("Q", p_big, 9, 0, newLimitToday={"limit": 2, "today": today}),
        deck("R", p_big, 9, 0, newLimit=6, newLimitToday={"limit": 1, "today": today - 1}),
        deck("S", p_big, 30, 45, reviewLimit=47),
    ]
    return [i for i in ids if "::" not in col.decks.get(i)["name"]]


def anki_counts(col) -> dict[str, tuple[int, int, int]]:
    out = {}

    def walk(node, prefix):
        for ch in node.children:
            name = prefix + ch.name
            out[name] = (ch.new_count, ch.learn_count, ch.review_count)
            walk(ch, name + "::")
    walk(col.sched.deck_due_tree(), "")
    return out


def reader_counts(sd: str, names: list[str]) -> dict[str, tuple[int, int, int]]:
    sim = os.environ.get("SIM_ENV", "simulator_x4_pro")
    fw = ROOT / "firmware"
    # No window: a window takes keyboard focus, and keys typed meanwhile reach the
    # simulator (P is the power key: a hold puts it to sleep).
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", CROSSPOINT_SIM_SD=sd, CROSSPOINT_SIM_SCREEN_TEXT="1",
               CROSSPOINT_SIM_INPUT_SCRIPT="2500:ENTER;6000:QUIT")
    r = subprocess.run([os.environ.get("SIM_BIN") or str(fw / f".pio/build/{sim}/program")], cwd=fw, env=env, capture_output=True, text=True,
                       timeout=120)
    screens = [ln for ln in (r.stdout + r.stderr).splitlines() if "SCREEN:" in ln and "| miniAnki |" in ln]
    parts = [p.strip() for p in screens[-1].split("|")]
    out = {}
    leaves = {n.rsplit("::", 1)[-1]: n for n in names}
    for i, p in enumerate(parts[:-1]):
        m = re.fullmatch(r"(\d+)\s+(\d+)\s+(\d+)", parts[i + 1])
        if p in leaves and m:
            out[leaves[p]] = tuple(int(x) for x in m.groups())
    return out


def main() -> int:
    from anki.collection import Collection

    ok = True
    for ignore, all_parents in ((False, False), (True, False), (False, True), (True, True)):
        tmp = tempfile.mkdtemp()
        col = Collection(os.path.join(tmp, "c.anki2"))
        top = build(col, ignore, all_parents)
        if all_parents:  # export only a subdeck: its parent's limits still count, as in Anki
            top = [col.decks.id_for_name("P::C2")] + [i for i in top if col.decks.name(i) != "P"]
        expect = anki_counts(col)
        sd = os.path.join(tmp, "sd")
        export_decks(col, top, sd, os.path.join(tmp, "st"))
        col.close()
        got = reader_counts(sd, list(expect))
        label = f"ignore_review_limit={ignore} all_parent_limits={all_parents}"
        for name, exp in expect.items():
            if name == "Default" or (all_parents and name in ("P", "P::C1")):
                continue  # P is listed without its own cards and C1 is not exported here
            mark = "ok " if got.get(name) == exp else "BAD"
            ok &= mark == "ok "
            print(f"{mark} {label:45} {name:10} anki(new,learn,review)={exp} reader={got.get(name)}")
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
