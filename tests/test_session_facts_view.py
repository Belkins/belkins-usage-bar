"""Wave 6 as the Belkins widget draws it (SPEC-CAPACITY 18.5, with 18.1 and 18.2 for the shapes).

What these tests hold, and why each matters:

* a drawn session row is the parent of a native submenu: its facts exactly as the model made them
  (the view composes none: a figure the model did not read must not appear because the view
  guessed it), then ``Open folder``, the pin choices, and ``End…`` when the row may be ended. Each
  action sends exactly that row's line: an Open folder or an End that reached another session
  would show or end the wrong one. A row with nothing to list gets no submenu, the row's own
  click, End pill and tooltip stay as they were, and the ``+N more`` submenu keeps its entries;
* the pin choices act on the session's folder and never draw it: no path reaches a menu row;
* the heading is drawn whole, a copied session's tooltip names its parent, and the Machine rows
  carry the swap growth and the compressor in ``bswap capacity``'s words, a figure not read left
  out rather than drawn as zero;
* in the ``Hold work`` group's overflow every row has its own ``Move…`` that asks first with
  exactly that row; a kept row never gets one, and a running batch takes them away;
* when no group may go the overview says why from the engine's counts, the commonest first, at
  most two and then ``and N more``; never a reason made up by the view;
* the Worktrees page says what an earlier tool moved aside, counted and sized, never named;
* the Settings tab's Mac row shows the worktree folder by its name (never its path; ``not set``
  when empty), its click asks the app's folder picker, its three switches write their own keys,
  and both sub-tabs stay inside 580 pt; every Mac page stays inside 760 pt.

The other lanes add the fields in their own trees: the stand-ins here carry exactly the fields of
SPEC 18.1 and 18.2. Fixtures are invented names (orbit-7c, pat-notes, /work/orbit). Nothing here
signals, moves, reveals or reads the live Mac: every action is a recording stand-in.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_session_facts_view.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from dataclasses import dataclass, fields, make_dataclass, replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import capacity, themes  # noqa: E402
from cc_usage_widget import control as CTL  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402
from cc_usage_widget.control import SessionLine  # noqa: E402
from cc_usage_widget.themes import belkins as B  # noqa: E402

import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402
import test_mac_widget as tm  # noqa: E402
import test_ui_redesign_ownership as uro  # noqa: E402
import test_worktrees_tab as wtab  # noqa: E402

NOW = base.NOW
MIB = 1024**2
GIB = 1024**3
TAB_PT = 760.0 - 143.0
"""The menu's 760 pt less the 143 every tab shows."""

# ---------------------------------------------------------------------------
# stand-ins with exactly the fields of SPEC-CAPACITY 18.1 and 18.2
# ---------------------------------------------------------------------------

_W6_FIELDS = (("model", str, ""), ("context_tokens", Any, None), ("growth", Any, None), ("children", tuple, ()),
              ("workflow_usd", Any, None), ("parent", str, ""), ("facts", tuple, ()))
_LINE_CLS: list[type] = []


def _w6(line: SessionLine, **w6: Any) -> Any:
    """*line* carrying the wave-6 fields: ``replace`` once the rows lane has added them to
    SessionLine, a frozen subclass with exactly those fields until then."""
    have = {f.name for f in fields(SessionLine)}
    if {n for n, _t, _d in _W6_FIELDS} <= have:
        return replace(line, **w6)
    if not _LINE_CLS:
        _LINE_CLS.append(make_dataclass("SessionLineW6", list(_W6_FIELDS), bases=(SessionLine,), frozen=True))
    return _LINE_CLS[0](**{f.name: getattr(line, f.name) for f in fields(SessionLine)}, **w6)


@dataclass(frozen=True)
class Aside:
    count: int
    size_min: int | None
    partial: bool


FACTS_BUSY = (("process id", "830"), ("running for", "2 h 10 min"), ("model", "opus"), ("context", "41k tokens"),
              ("memory", "1.4 GB, +120 MB in 30 min"), ("largest children", "node vitest 300 MB"),
              ("tokens today", "1.2M"), ("spend today", "$11.80"), ("workflow runs", "2, $3.10"),
              ("copied from", "orbit-base"))
FACTS_WAIT = (("process id", "831"), ("running for", "40 min"), ("memory", "474 MB"))

BUSY = _w6(tm.BUSY, model="opus", parent="orbit-base", facts=FACTS_BUSY)
WAITS = _w6(tm.WAITS, model="", facts=FACTS_WAIT)
ENDS = tuple(_w6(ln, facts=(("process id", str(ln.pid)),)) for ln in tm._ends(2))
FACT_SESSIONS = (WAITS, BUSY) + ENDS


def _room(sessions: tuple[Any, ...]) -> Any:
    return ctab._room(sessions)


def _snap(sessions: tuple[Any, ...] = FACT_SESSIONS, wt: Any = tm.W11, *, registry: tuple[Any, ...] = (),
          accounts: tuple[Any, ...] = ()) -> Any:
    """The Mac tab's snapshot with *sessions* in its room; *registry* is the fleet's own records
    (``snapshot.sessions``, which the pin choices read) and *accounts* the panel's accounts."""
    snap = tm._ui(ctab._calm(leftovers=(ctab.PROVEN,)), _room(sessions), wt)
    return replace(snap, sessions=registry, accounts=accounts) if (registry or accounts) else snap


class _Rec(tm._Rec):
    """The Mac tab's recording actions plus the wave-6 ones the rows lane adds to ThemeActions."""

    def __init__(self, *, open_folder: bool = True) -> None:
        super().__init__()
        self.opened_lines: list[Any] = []
        self.end_lines: list[Any] = []
        self.pins: list[tuple[str, int]] = []
        self.unpins: list[str] = []
        self.picks = 0
        self._open_folder = open_folder

    def actions(self) -> Any:
        acts = super().actions()
        base_acts = acts._base
        base_acts = replace(base_acts, session_end=lambda line: (self.ends.append(line.pid), self.end_lines.append(line)),
                            pin_session_dir=lambda cwd, slot: self.pins.append((cwd, slot)),
                            unpin_session_dir=lambda cwd: self.unpins.append(cwd))
        extra = dict(acts.__dict__)
        extra.pop("_base")
        # ThemeActions carries session_open_folder (SPEC-CAPACITY 18.1); "no Open folder" is an
        # actions object whose action is absent (None), which the view must not offer.
        extra["session_open_folder"] = (lambda line: self.opened_lines.append(line)) if self._open_folder else None
        extra["pick_worktree_root"] = self._pick
        return wtab._plus(base_acts, **extra)

    def _pick(self) -> None:
        self.picks += 1


def _session_rows(mac: list[Any]) -> list[Any]:
    return [b for b in mac if re.fullmatch(r"belkins-mac-session-\d+", b.key or "")]


def _row_of(mac: list[Any], room: Any, line: Any) -> Any:
    i = list(room.sessions).index(line)
    return tm._key(mac, f"belkins-mac-session-{i}")


def _sub(block: Any) -> tuple[Any, ...]:
    return tuple(getattr(block, "submenu_rows", None) or ())


def _entry(block: Any, left: str) -> Any:
    hits = [e for e in _sub(block) if e[0] == left]
    assert len(hits) == 1, (left, [e[0] for e in _sub(block)])
    return hits[0]


# ---------------------------------------------------------------------------
# 1. the session row's submenu
# ---------------------------------------------------------------------------


def test_a_rows_submenu_lists_its_facts_then_open_folder_then_end_in_that_order() -> None:
    """The facts first, exactly the model's pairs in its order and with no action; then Open
    folder; then End… for a row that may be ended. A person reading what a session is should see
    the model's words, and the actions after them."""
    rec = _Rec()
    snap = _snap()
    mac = tm._page(snap, "sessions", rec.actions())
    busy = _row_of(mac, snap.control, BUSY)
    entries = _sub(busy)
    assert [(e[0], e[1]) for e in entries[:len(FACTS_BUSY)]] == list(FACTS_BUSY), entries
    assert all(e[3] is None for e in entries[:len(FACTS_BUSY)]), entries
    assert [e[0] for e in entries[len(FACTS_BUSY):]] == ["Open folder"], entries
    end_row = _row_of(mac, snap.control, ENDS[0])
    assert [e[0] for e in _sub(end_row)] == ["process id", "Open folder", "End…"], _sub(end_row)


def test_facts_are_printed_as_given_and_never_composed_in_the_view() -> None:
    """A row whose facts leave the model out shows no model, even though the line carries one;
    a value is printed byte for byte. The model is the one place a fact is worded and checked as
    read; a view that adds or rewords one could show a figure nobody read."""
    line = _w6(tm.BUSY, model="opus", parent="", growth=5 * MIB, context_tokens=41_000,
               facts=(("memory", "1.4 GB, +120 MB in 30 min"),))
    snap = _snap((line,))
    mac = tm._page(snap, "sessions", _Rec().actions())
    entries = _sub(_row_of(mac, snap.control, line))
    facts = [(e[0], e[1]) for e in entries if e[3] is None]
    assert facts == [("memory", "1.4 GB, +120 MB in 30 min")], entries
    assert not any("opus" in f"{e[0]} {e[1]}" or "41" in f"{e[0]} {e[1]}" for e in entries), entries


def test_open_folder_and_end_send_exactly_that_rows_line() -> None:
    """Every drawn row's Open folder sends that row's own line object, and End… in a submenu the
    same line the row's End pill sends: a reveal or an end that reached another session would act
    on the wrong one."""
    rec = _Rec()
    snap = _snap()
    mac = tm._page(snap, "sessions", rec.actions())
    rows = _session_rows(mac)
    assert len(rows) == len(FACT_SESSIONS), [b.key for b in mac]
    for line in FACT_SESSIONS:
        rec.opened_lines.clear()
        _entry(_row_of(mac, snap.control, line), "Open folder")[3]()
        assert len(rec.opened_lines) == 1 and rec.opened_lines[0] is line, (line.name, rec.opened_lines)
    for line in ENDS:
        rec.end_lines.clear()
        _entry(_row_of(mac, snap.control, line), "End…")[3]()
        assert len(rec.end_lines) == 1 and rec.end_lines[0] is line, (line.name, rec.end_lines)


def test_a_row_with_no_fact_and_no_action_gets_no_submenu() -> None:
    """With the real actions every row has Open folder (SPEC-CAPACITY 18.5), so a row with no
    fact, no folder to pin and not endable lists exactly that one entry, and its own click does
    nothing and keeps the menu open. Where the actions carry no Open folder there is nothing to
    list, so no submenu (an empty one is a dead arrow); the same row with one fact gets one."""
    bare = (tm.BUSY, tm.WAITS)
    snap = _snap(bare)
    rec = _Rec()
    mac = tm._page(snap, "sessions", rec.actions())
    for block in _session_rows(mac):
        assert [e[0] for e in _sub(block)] == ["Open folder"], (block.key, _sub(block))
        block.action()
        assert block.keep_open is True and rec.opened_lines == [] and rec.end_lines == [], block.key
    real = tm._page(snap, "sessions", themes.ThemeActions())
    assert all([e[0] for e in _sub(b)] == ["Open folder"] for b in _session_rows(real)), [_sub(b) for b in real]
    mac = tm._page(snap, "sessions", _Rec(open_folder=False).actions())
    for block in _session_rows(mac):
        assert not getattr(block, "submenu_rows", None), (block.key, getattr(block, "submenu_rows", None))
        assert block.action is None, (block.key, block.action)  # its click is untouched too
    one = _w6(tm.BUSY, facts=(("process id", "830"),))
    snap = _snap((one, tm.WAITS))
    mac = tm._page(snap, "sessions", _Rec(open_folder=False).actions())
    assert [e[0] for e in _sub(_row_of(mac, snap.control, one))] == ["process id"]
    assert not _sub(_row_of(mac, snap.control, tm.WAITS))


def test_the_rows_own_click_end_pill_and_tooltip_stay_as_they_were() -> None:
    """The submenu is added, nothing taken: an endable row's click and its End pill still send its
    line and close the menu; a row that only has a submenu does nothing on a click and keeps the
    menu open; the tooltip is the model's, plus the parent's name for a copied session."""
    rec = _Rec()
    snap = _snap()
    mac = tm._page(snap, "sessions", rec.actions())
    end_row = _row_of(mac, snap.control, ENDS[1])
    end_row.action()
    end_row.on_click_x(B.X1 - 10.0)
    assert rec.end_lines == [ENDS[1], ENDS[1]], rec.end_lines
    assert end_row.keep_open is False
    busy = _row_of(mac, snap.control, BUSY)
    before = len(rec.end_lines) + len(rec.opened_lines)
    busy.action()
    assert len(rec.end_lines) + len(rec.opened_lines) == before and busy.keep_open is True
    assert busy.tooltip.startswith(CTL.row_tip(BUSY, at=float(snap.control.built_at))), busy.tooltip
    # One mention of the parent, the model's: row_tip names it, so the view adds nothing.
    assert busy.tooltip.casefold().count("copied from orbit-base") == 1, busy.tooltip
    waits = _row_of(mac, snap.control, WAITS)
    assert "copied from" not in waits.tooltip.casefold(), waits.tooltip
    # Where a tip does not name the parent the view adds it, once; any case counts as named.
    assert B._ses_parent_tip(BUSY, "orbit-7c") == "orbit-7c\nCopied from orbit-base"
    assert B._ses_parent_tip(BUSY, "orbit-7c\nCOPIED FROM orbit-base") == "orbit-7c\nCOPIED FROM orbit-base"
    assert B._ses_parent_tip(WAITS, "docs-review") == "docs-review"


def test_the_more_submenu_keeps_its_entries() -> None:
    """A folded fleet: the ``+N more`` line's submenu still lists every folded row with its own End
    (the rows' submenus are added beside it, not in place of it)."""
    sessions = tuple(_w6(ln, facts=(("process id", str(ln.pid)),)) for ln in tm._sixteen().control.sessions)
    rec = _Rec()
    snap = _snap(sessions)
    mac = tm._page(snap, "sessions", rec.actions())
    more = tm._key(mac, "belkins-mac-sessions-more")
    drawn = {int(b.key.rsplit("-", 1)[1]) for b in _session_rows(mac)}
    folded = [ln for i, ln in enumerate(snap.control.sessions) if i not in drawn]
    assert folded and len(_sub(more)) == len(folded), (len(folded), _sub(more))
    names = {CTL.row_cells(ln, at=float(snap.control.built_at))[0] for ln in folded}
    assert {e[0] for e in _sub(more)} == names, (_sub(more), names)
    assert not any(e[0] in ("Open folder", "process id") for e in _sub(more)), _sub(more)


def test_pin_choices_act_on_the_folder_and_never_draw_it() -> None:
    """The pin choices the Classic layout offers, from the fleet's record of the session: one per
    switchable Claude account (the default login says it launches unpinned), Unpin while pinned.
    The folder travels to the action; no title or tooltip carries it."""
    acct = (AccountRow(slot=2, alias="main", email="main@example.com", is_active=True, vendor=VENDOR_CLAUDE),
            AccountRow(slot=3, alias="pat", email="pat@example.com", is_active=False, vendor=VENDOR_CLAUDE),
            AccountRow(slot=4, alias="frozen", email="frozen@example.com", is_active=False, vendor=VENDOR_CLAUDE,
                       switchable=False))
    reg = (fleet.SessionRow(pid=BUSY.pid, cwd="/work/orbit", name="orbit-7c", session_id=BUSY.session_id,
                            pinned_here=True),
           fleet.SessionRow(pid=WAITS.pid, cwd="/work/docs", name="docs-review", session_id="another-session"))
    rec = _Rec()
    snap = _snap(registry=reg, accounts=acct)
    mac = tm._page(snap, "sessions", rec.actions())
    busy = _sub(_row_of(mac, snap.control, BUSY))
    pins = [e for e in busy if e[0] == "Pin folder to"]
    assert [e[1] for e in pins] == ["2 main", "3 pat"], busy
    assert "default login" in pins[0][2] and "default login" not in pins[1][2], pins
    for e in pins:
        e[3]()
    _entry(_row_of(mac, snap.control, BUSY), "Unpin folder")[3]()
    assert rec.pins == [("/work/orbit", 2), ("/work/orbit", 3)] and rec.unpins == ["/work/orbit"], (rec.pins,
                                                                                                    rec.unpins)
    # A record of another session id at the same pid is not this session: no pin offered.
    assert not [e for e in _sub(_row_of(mac, snap.control, WAITS)) if e[0].startswith(("Pin", "Unpin"))]
    for block in _session_rows(mac):
        for e in _sub(block):
            assert "/work" not in f"{e[0]} {e[1]} {e[2]}", e
        assert "/work" not in (block.tooltip or "") and "/work" not in " ".join(tm._texts([block]))


def test_the_heading_is_drawn_whole_on_two_lines_when_it_does_not_fit() -> None:
    """The 18.1 heading is the model's words: the title keeps what fits and the rest goes under
    it, nothing cut, and the page still fits."""
    long_s = "Sessions · 12 · average 610 MB · largest 1.9 GB"
    orig = CTL.sessions_heading
    CTL.sessions_heading = lambda room: long_s  # type: ignore[assignment]
    try:
        mac = tm._page(_snap(), "sessions", _Rec().actions())
        back = tm._key(mac, "mac-back@sessions")
        fitted = ctab._fitted([back])
        assert "Sessions · 12" in fitted and "average 610 MB · largest 1.9 GB" in fitted, fitted
        assert not any("…" in s for s in fitted), fitted
        assert sum(b.height for b in mac) <= TAB_PT
    finally:
        CTL.sessions_heading = orig  # type: ignore[assignment]
    # A heading that fits stays one line: the count alone, as the model says it while any row's
    # memory was not read.
    unread = (replace(WAITS, footprint=None), BUSY)
    assert CTL.sessions_heading(ctab._room(unread)) == "Sessions · 2"
    short = tm._key(tm._page(_snap(unread), "sessions", _Rec().actions()), "mac-back@sessions")
    assert short.height == 42.0 + 4.0 or short.height == 42.0, short.height


# ---------------------------------------------------------------------------
# 2. the Machine rows
# ---------------------------------------------------------------------------


def test_the_machine_rows_carry_swap_growth_and_the_compressor_in_the_clis_words() -> None:
    """``1.2 GB more in 10 min`` after the swap and ``2.0 GB of RAM holding 6.0 GB``, as ``bswap
    capacity`` prints them; an unread growth (0) or compressor (0) is left out, never ``0 B``."""
    cap = base._cap()
    m = replace(cap.machine, swap_growth_10min=1288490188, compressor_occupied=2 * GIB, compressor_stored=6 * GIB)
    rows = {r.left: r for r in themes.capacity_view(replace(cap, machine=m)).group("machine")}
    swap = capacity.fmt_size(m.swap_used) + " in use of " + capacity.fmt_gb(m.swap_total) + " · 1.2 GB more in 10 min"
    assert rows["Swap"].right == swap, rows["Swap"].right
    assert rows["Compressor"].right == "2.0 GB of RAM holding 6.0 GB", rows["Compressor"].right
    order = [r.left for r in themes.capacity_view(replace(cap, machine=m)).group("machine")]
    assert order.index("Swap") + 1 == order.index("Compressor"), order
    unread = replace(cap.machine, swap_growth_10min=0, compressor_occupied=0, compressor_stored=0)
    rows = {r.left: r for r in themes.capacity_view(replace(cap, machine=unread)).group("machine")}
    assert "more in 10 min" not in rows["Swap"].right and "Compressor" not in rows, rows


# ---------------------------------------------------------------------------
# 3. worktrees: the overflow's Move…, why nothing can go, what was moved aside
# ---------------------------------------------------------------------------

WORK15 = tuple(wtab._wt(200 + i, "changes", f"{i + 1} uncommitted or untracked files: notes", tier="work",
                        repo="atlas-db", name=f"work-{i:02d}", size_min=(400 - i) * MIB) for i in range(15))
STAY15 = tuple(wtab._wt(300 + i, "in_use", "a session works here", repo="pat-notes", name=f"busy-{i:02d}",
                        size_min=(90 - i) * MIB) for i in range(15))


def test_every_work_row_of_the_overflow_has_its_own_move_with_exactly_that_row() -> None:
    """Rows past the page's first twelve were only revealed before; now each ``Hold work`` row in
    ``Show N more`` moves exactly its own folder through the one-folder move (asked first)."""
    rec = _Rec()
    snap = _snap(wt=wtab._snap_wt(*WORK15))
    page = tm._page(snap, "wt:work", rec.actions())
    more = tm._key(page, "mac-group-more")
    entries = _sub(more)
    shown = {b.key for b in page if (b.key or "").startswith("mac-group-row-")}
    assert len(entries) == 15 - len(shown) and entries, (len(entries), len(shown))
    rest = themes.worktree_tier(snap.worktrees, "work").rows[len(shown):]
    for row, e in zip(rest, entries):
        assert e[1].endswith("Move…") and "asked first" in e[2], e
        rec.ones.clear()
        e[3]()
        assert rec.ones == [row.token], (row.name, rec.ones)
    assert rec.reveals == [], rec.reveals


def _stamped(rows: tuple[Any, ...], first: float) -> tuple[Any, ...]:
    """*rows* with ``Worktree.created`` (when the folder was made) set: one stamp per row,
    *first* and up by one."""
    return tuple(replace(r, created=first + i) for i, r in enumerate(rows))


def test_a_single_folder_move_hands_the_action_the_very_row_that_was_drawn() -> None:
    """The one-folder Move refuses a folder replaced since it was drawn by comparing the drawn
    row's ``created`` stamp with the folder on disk (review V2, SPEC-CAPACITY 18). That holds only
    if the row the action receives IS the row the snapshot drew: a row rebuilt from its token or
    name would carry no stamp, or a newer one, and a replaced folder would move. So every route
    to one folder's Move (a drawn work row, its pill, an overflow entry) passes the drawn object
    itself, unchanged."""
    rows = _stamped(WORK15, 1_700_000_000.0)
    got: list[Any] = []
    acts = wtab._plus(themes.ThemeActions(worktree_reveal=lambda row: None), worktree_trash_one=got.append)
    snap = _snap(wt=wtab._snap_wt(*rows))
    drawn = themes.worktree_tier(snap.worktrees, "work").rows
    # The group holds the snapshot's own objects, largest first: no copy made on the way.
    assert len(drawn) == len(rows) and all(any(d is r for r in rows) for d in drawn), drawn
    page = tm._page(snap, "wt:work", acts)
    shown = [b for b in page if re.fullmatch(r"mac-group-row-\d+", b.key or "")]
    assert shown, [b.key for b in page]
    seen: list[Any] = []
    for i, block in enumerate(shown):
        got.clear()
        block.action()
        block.on_click_x(B.X1 - 8.0)  # the row's own Move… pill
        assert len(got) == 2 and all(r is drawn[i] for r in got), (drawn[i].name, got)
        seen.append(got[0])
    entries = _sub(tm._key(page, "mac-group-more"))
    assert len(entries) == len(WORK15) - len(shown), (len(entries), len(shown))
    for row, e in zip(drawn[len(shown):], entries):
        got.clear()
        e[3]()
        assert len(got) == 1 and got[0] is row, (row.name, got)
        seen.append(got[0])
    # Every folder reached the action with its own stamp, none lost and none swapped.
    stamps = sorted(getattr(r, "created", None) for r in seen)
    assert stamps == [1_700_000_000.0 + i for i in range(15)], stamps


def test_a_kept_row_and_a_running_batch_get_no_move() -> None:
    """The Stay group's overflow only reveals; while a batch moves, the work overflow only
    reveals too; and asked to move a mixed list, only the work rows move."""
    rec = _Rec()
    snap = _snap(wt=wtab._snap_wt(*STAY15))
    stay = tm._key(tm._page(snap, "wt:stay", rec.actions()), "mac-group-more")
    assert "Move" not in (stay.tooltip or "") and "Move" not in (stay.ax or ""), (stay.tooltip, stay.ax)
    for e in _sub(stay):
        assert "Move" not in e[1] and "Move" not in e[2], e
        e[3]()
    assert rec.ones == [] and len(rec.reveals) == len(_sub(stay)), (rec.ones, rec.reveals)
    rec = _Rec()
    moving = _snap(wt=replace(wtab._snap_wt(*WORK15), moving=(1, 3), moving_tier="safe"))
    more = tm._key(tm._page(moving, "wt:work", rec.actions()), "mac-group-more")
    for e in _sub(more):
        assert "Move" not in e[1], e
        e[3]()
    assert rec.ones == [], rec.ones
    rec = _Rec()
    mixed = B._wt_submenu((WORK15[0], STAY15[0], tm.SAFE[0], tm.LOCAL[0]), rec.actions(), move=True)
    for e in mixed:
        if e[3] is not None:
            e[3]()
    assert rec.ones == [WORK15[0].token], rec.ones
    assert [("Move…" in e[1]) for e in mixed] == [True, False, False, False], mixed


WHY = (("changes", 12), ("in_use", 3), ("maker", 2), ("recent", 2))
WHY_LINE = "Nothing can go: changes (12), in use (3) and 4 more"


def _no_group(**extra: Any) -> Any:
    return tm._wt_plus(wtab._snap_wt(*(tm.WORK + tm.STAY)), **extra)


def test_when_nothing_can_go_the_disk_card_says_why_from_the_engines_counts() -> None:
    """The commonest reason first, at most two, then the folders of the rest; the tooltip names
    each. In the card's folded line (memory says no) and in its full form alike. A bare "no"
    teaches nothing; a reason the engine did not give would be a guess."""
    assert themes.wt_why_none_line(_no_group(counts_why=WHY))[0] == WHY_LINE
    tip = themes.wt_why_none_line(_no_group(counts_why=WHY))[1]
    for words, n in (("changes", 12), ("in use", 3), ("not made by Claude Code", 2), ("recent", 2)):
        assert f"{words}: {n}" in tip, tip
    full = tm._page(_snap(wt=_no_group(counts_why=WHY)), "overview", _Rec().actions())
    line = tm._key(full, "mac-disk-none")
    assert tm._texts([line]) == [WHY_LINE], tm._texts([line])  # one line, whole
    folded = tm._page(tm._ui(replace(base._critical(), leftovers=(ctab.PROVEN,)),
                             ctab._room(FACT_SESSIONS, replace(ctab.NO_CRIT, machine="no", quota="yes")),
                             _no_group(counts_why=WHY)), "overview", _Rec().actions())
    assert tm._texts([tm._key(folded, "mac-disk-line")]) == [WHY_LINE]
    assert themes.wt_why_none_line(_no_group(counts_why=WHY[:2]))[0] == "Nothing can go: changes (12), in use (3)"
    # A code this view has no words for is still told, never dropped.
    assert themes.wt_why_none_line(_no_group(counts_why=(("tier_changed", 1),)))[0] == "Nothing can go: tier changed (1)"
    # Only two reasons or none read: no "and 0 more", and the card keeps its own words.
    assert themes.wt_why_none_line(_no_group(counts_why=()))[0] == ""
    keep = tm._page(_snap(wt=_no_group()), "overview", _Rec().actions())
    assert " ".join(tm._texts([tm._key(keep, "mac-disk-none")])) == "No worktree can go without a look"


def test_while_the_read_is_partial_nothing_can_go_is_said_so_far() -> None:
    """A partial read has not judged every folder: one still unread may prove safe, and the
    engine's counts leave those out. So until the read is whole the line says ``so far``, in the
    card's full form, its folded line and its tooltip line alike; only a complete read says
    ``Nothing can go:`` flat (review V1, SPEC-CAPACITY 18.2)."""
    part = tm._wt_plus(wtab._snap_wt(*(tm.WORK + tm.STAY), partial=True), counts_why=WHY)
    so_far = "Nothing can go so far: changes (12), in use (3) and 4 more"
    assert themes.wt_why_none_line(part)[0] == so_far
    full = tm._page(_snap(wt=part), "overview", _Rec().actions())
    card = tm._key(full, "mac-disk-none")
    assert tm._texts([card]) == [so_far], tm._texts([card])
    assert (card.tooltip or "").startswith(so_far + "\n"), card.tooltip
    folded = tm._page(tm._ui(replace(base._critical(), leftovers=(ctab.PROVEN,)),
                             ctab._room(FACT_SESSIONS, replace(ctab.NO_CRIT, machine="no", quota="yes")),
                             part), "overview", _Rec().actions())
    line = tm._key(folded, "mac-disk-line")
    # The folded line beside its icon and chevron is narrower: the two words more wrap it at a
    # space, every word kept (the helper never cuts).
    assert " ".join(tm._texts([line])) == so_far, tm._texts([line])
    assert (line.tooltip or "").startswith(so_far + "\n"), line.tooltip
    # The same reasons on a complete read: the flat words, no "so far".
    assert themes.wt_why_none_line(_no_group(counts_why=WHY))[0] == WHY_LINE


def test_the_reason_line_is_not_drawn_while_a_group_can_go() -> None:
    """With Can go (or a yours or local group) on the Mac, something can go: no "Nothing can go"."""
    for wt in (tm._wt_plus(tm.W11, counts_why=WHY),
               tm._wt_plus(wtab._snap_wt(*(tm.LOCAL + tm.WORK + tm.STAY)), counts_why=WHY)):
        texts = " ".join(tm._texts(tm._page(_snap(wt=wt), "overview", _Rec().actions())))
        assert "Nothing can go" not in texts, texts


def test_the_worktrees_page_says_what_was_moved_aside_earlier_never_by_name() -> None:
    """Counted and sized; ``at least`` while the walk is partial; ``size not read`` without a
    figure; no line without an aside; no name of any folder; nothing to click."""
    assert themes.wt_aside_line(tm._wt_plus(tm.W11, aside=Aside(3, 1288490188, False))) == \
        "Moved aside earlier: 3 folders, 1.2 GB"
    assert themes.wt_aside_line(tm._wt_plus(tm.W11, aside=Aside(3, 1288490188, True))) == \
        "Moved aside earlier: 3 folders, at least 1.2 GB"
    assert themes.wt_aside_line(tm._wt_plus(tm.W11, aside=Aside(1, None, True))) == \
        "Moved aside earlier: 1 folder, size not read"
    assert themes.wt_aside_line(tm._wt_plus(tm.W11, aside=None)) == ""
    assert themes.wt_aside_line(tm.W11) == ""
    page = tm._page(_snap(wt=tm._wt_plus(tm.W11, aside=Aside(3, 1288490188, True))), "worktrees", _Rec().actions())
    line = tm._key(page, "mac-wt-aside")
    assert " ".join(tm._texts([line])) == "Moved aside earlier: 3 folders, at least 1.2 GB"
    assert line.action is None, line.action
    names = {r.name for r in tm.ALL} | {r.repo for r in tm.ALL}
    assert not any(n in (line.tooltip or "") for n in names), line.tooltip


def test_every_worktree_page_with_the_new_lines_fits_760pt() -> None:
    """The aside line, a long overflow and the reason line are inside the tab's 617 pt, folded by
    the existing order (the Trash rows fold first on the Worktrees page)."""
    trashed = tuple(wtab.TRASHED.__class__(**{**{f.name: getattr(wtab.TRASHED, f.name) for f in fields(wtab.TRASHED)},
                                              "token": f"tr:{i:06d}", "name": f"gone-{i}"}) for i in range(8))
    wt = tm._wt_plus(replace(wtab._snap_wt(*(tm.ALL + WORK15 + STAY15)), trashed=trashed),
                     aside=Aside(3, 1288490188, True), counts_why=WHY)
    for page in ("overview", "worktrees", "wt:work", "wt:stay"):
        blocks = tm._page(_snap(wt=wt), page, _Rec().actions())
        assert sum(b.height for b in blocks) <= TAB_PT, (page, sum(b.height for b in blocks))
    for page in ("overview", "worktrees"):
        blocks = tm._page(_snap(wt=_no_group(counts_why=WHY, aside=Aside(3, 1288490188, True))), page,
                          _Rec().actions())
        assert sum(b.height for b in blocks) <= TAB_PT, (page, sum(b.height for b in blocks))


# ---------------------------------------------------------------------------
# 4. Settings: the Mac row
# ---------------------------------------------------------------------------


def _settings(snap: Any, actions: Any, sub: str) -> list[Any]:
    blocks = B.build(snap, uro.UI_NOW, actions)
    B.set_cfg_subtab(sub)
    return uro._visible(blocks, "config")


def test_the_mac_row_shows_the_worktree_folder_by_name_and_its_click_asks_the_picker() -> None:
    """The folder's name, never the path that leads to it (a path in a menu row tells anyone
    looking at the screen where a client's work sits); ``not set`` when empty; the click asks the
    app's folder picker and closes the menu, since a picker cannot open over a tracking menu."""
    rec = _Rec()
    with uro._UiSandbox():
        snap = uro.vlad_fleet_snapshot()
        snap = replace(snap, settings={**snap.settings, "worktree_root": "/work/clients/orbit-7c/"})
        eng = _settings(snap, rec.actions(), "engine")
        row = uro._by_key(eng, "belkins-cfg-mac-bar")
        drawn = [t["drawn"] for t in uro._paint(row).texts]
        assert "orbit-7c" in drawn, drawn
        assert not any("/" in t or "clients" in t for t in drawn), drawn
        assert "/work" not in (row.tooltip or "") and "clients" not in (row.tooltip or ""), row.tooltip
        seg = (B.W_INNER - 12.0) / 4.0
        row.on_click_x(B.X0 + 3 * (seg + 4.0) + seg / 2.0)
        assert rec.picks == 1 and rec.settings == [], (rec.picks, rec.settings)
        assert row.keep_open is False
        empty = replace(snap, settings={**snap.settings, "worktree_root": ""})
        row = uro._by_key(_settings(empty, rec.actions(), "engine"), "belkins-cfg-mac-bar")
        assert "not set" in [t["drawn"] for t in uro._paint(row).texts]


def test_the_three_switches_write_their_own_keys() -> None:
    """Capacity, the account-question notice and the thinking notice, each its own key of the
    settings the panel already reads (SPEC 17.8, 18.2), each flipped from its default (on)."""
    rec = _Rec()
    with uro._UiSandbox():
        snap = uro.vlad_fleet_snapshot()
        row = uro._by_key(_settings(snap, rec.actions(), "engine"), "belkins-cfg-mac-bar")
        texts = [t["drawn"] for t in uro._paint(row).texts]
        for want in ("Capacity: ON", "Asks: ON", "Think: ON"):
            assert want in texts, texts
        seg = (B.W_INNER - 12.0) / 4.0
        for i in range(3):
            row.on_click_x(B.X0 + i * (seg + 4.0) + seg / 2.0)
        assert rec.settings == [("capacity_enabled", False), ("notify_session_asking", False),
                                ("notify_thinking_dropped", False)], rec.settings
        texts = [t["drawn"] for t in uro._paint(row).texts]
        for want in ("Capacity: OFF", "Asks: OFF", "Think: OFF"):
            assert want in texts, texts


def test_both_settings_sub_tabs_fit_580pt_and_no_label_is_cut() -> None:
    """The Mac row is inside the Settings budget (it folded the STRATEGY and RESET RADAR labels
    into the ones above them), and no text on the Engine sub-tab is cut."""
    with uro._UiSandbox():
        for snap in (uro.vlad_fleet_snapshot(),):
            for sub in ("display", "engine"):
                vis = _settings(snap, _Rec().actions(), sub)
                assert sum(b.height for b in vis) <= 580.0, (sub, sum(b.height for b in vis))
            eng = _settings(snap, _Rec().actions(), "engine")
            for key in ("belkins-cfg-mac-bar", "belkins-cfg-thresh-bar", "belkins-cfg-poll-bar"):
                rp = uro._paint(uro._by_key(eng, key))
                assert not any(t["clipped"] for t in rp.texts), (key, rp.texts)


# ---------------------------------------------------------------------------
# 5. every Mac page with the wave-6 rows fits
# ---------------------------------------------------------------------------


def test_every_mac_page_fits_760pt_with_facts_on_every_row() -> None:
    """Facts live in submenus, so rows keep their height; a ninety-row fleet with facts on every
    row still folds to fit, and every drawn row has its submenu."""
    import test_needs_view as nv

    sessions, needs = nv._ninety()
    sessions = tuple(_w6(ln, facts=(("process id", str(ln.pid)),)) for ln in sessions)
    snap = nv._plus(_snap(sessions), needs)
    for page in ("overview", "sessions", "worktrees", "memory"):
        blocks = tm._page(snap, page, _Rec().actions())
        assert sum(b.height for b in blocks) <= TAB_PT, (page, sum(b.height for b in blocks))
    mac = tm._page(snap, "sessions", _Rec().actions())
    rows = _session_rows(mac)
    assert rows and all(_sub(b) for b in rows), [b.key for b in rows if not _sub(b)]


# ---------------------------------------------------------------------------
# 6. the real objects of the other lanes, with no stand-in (the join of wave 6)
# ---------------------------------------------------------------------------


def test_real_lines_from_control_build_draw_their_facts_in_the_row_submenu() -> None:
    """The rows lane's own SessionLine, built by control.build from the fixtures of
    test_session_facts (a copied session with every fact read): the Sessions page draws its
    facts exactly as the model made them, in its order and labels, then Open folder; the
    tooltip names the parent once. The stand-ins above use lower-case labels the model never
    writes, so only real lines prove the view prints the model's own pairs."""
    import test_session_facts as sf
    from cc_usage_widget.capacity import CapacitySnapshot, Machine

    cap = CapacitySnapshot(sampled_at=sf.NOW - 2, machine=Machine(ram_total=48 * GIB, wanted=40 * GIB,
                                                                  available=7 * GIB),
                           headroom=4, sessions=(sf._load(),))
    room = CTL.build((sf._row(), sf._parent_row()), cap, sf._spend(), None, account_of=lambda _s: "", now=sf.NOW,
                     settings={"capacity_enabled": True, "capacity_interval_seconds": 10})
    line = next(ln for ln in room.sessions if ln.pid == sf.PID)
    assert type(line) is SessionLine and line.parent == "atlas-2b", line
    assert len(line.facts) == 10 and line.facts[0] == ("Process ID", str(sf.PID)), line.facts
    snap = tm._ui(ctab._calm(leftovers=(ctab.PROVEN,)), room)
    rec = _Rec()
    mac = tm._page(snap, "sessions", rec.actions())
    block = _row_of(mac, snap.control, line)
    entries = _sub(block)
    assert [(e[0], e[1]) for e in entries[:len(line.facts)]] == list(line.facts), entries
    assert all(e[3] is None for e in entries[:len(line.facts)]), entries
    after = [e[0] for e in entries[len(line.facts):]]
    assert after == (["Open folder", "End…"] if line.can_end else ["Open folder"]), after
    _entry(block, "Open folder")[3]()
    assert len(rec.opened_lines) == 1 and rec.opened_lines[0] is line, rec.opened_lines
    assert block.tooltip.casefold().count("copied from atlas-2b") == 1, block.tooltip
    parent = next(ln for ln in room.sessions if ln.pid == sf.PARENT_PID)
    assert "copied from" not in _row_of(mac, snap.control, parent).tooltip.casefold()


def test_a_real_engine_snapshot_draws_why_nothing_can_go_and_what_was_moved_aside() -> None:
    """The worktrees lane's own WorktreeSnapshot, read by a real engine from a throwaway
    repository (as test_worktrees_aside makes them): two folders with changes, one locked, none
    that may go, and one folder an earlier tool moved aside. The disk card says why from the
    engine's counts_why and the Worktrees page carries the aside line, both read from the real
    fields; no folder name of the moved-aside one is drawn."""
    import shutil

    import test_worktrees_aside as wa

    repo = wa._Repo()
    try:
        dirty_a, dirty_b = repo.add("dirty-a"), repo.add("dirty-b")
        locked = repo.add("locked")
        for folder in (dirty_a, dirty_b):
            (folder / "README.md").write_text("orbit, edited\n")
        wa._git(repo.main, "worktree", "lock", str(locked))
        wa._moved_worktree(repo.trees / ".ccd-trash-a1", files=2)
        eng = repo.engine()
        wa._walk_all(eng)
        wt = eng.read_slice(1000.0)
        while wt.partial:
            wt = eng.read_slice(1000.0)
        assert not any(w.offered for w in wt.items), [(w.name, w.refusal) for w in wt.items]
        assert wt.counts_why == (("changes", 2), ("locked", 1)), wt.counts_why
        assert wt.aside is not None and wt.aside.count == 1 and wt.aside.partial is False, wt.aside
        assert wt.aside.size_min is not None and wt.aside.size_min >= 2 * 40_000, wt.aside
        snap = _snap(wt=wt)
        card = tm._key(tm._page(snap, "overview", _Rec().actions()), "mac-disk-none")
        assert tm._texts([card]) == ["Nothing can go: changes (2), locked (1)"], tm._texts([card])
        page = tm._page(snap, "worktrees", _Rec().actions())
        line = tm._key(page, "mac-wt-aside")
        want = "Moved aside earlier: 1 folder, " + capacity.fmt_size(wt.aside.size_min)
        assert " ".join(tm._texts([line])) == want, (tm._texts([line]), want)
        drawn = " ".join(tm._texts(page)) + " ".join(b.tooltip or "" for b in page)
        assert ".ccd-trash-a1" not in drawn and "a1" not in " ".join(tm._texts([line])), drawn
    finally:
        shutil.rmtree(repo.top, ignore_errors=True)


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)\(", source, flags=re.M)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
        B.set_mac_page("overview")
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print(f"ERROR: {len(orphans)} test(s) are defined in this file but were never collected: "
              + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
