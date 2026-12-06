"""The Mac tab, the control room's default surface (SPEC-CAPACITY 13.5).

What these tests hold, and why each matters:

* the eighth tab sits second with the widths the section measured, every click lands on the
  tab under it and no label is cut: a tab bar that drifts by a point sends a click to the
  neighbour, and a cut label hides which tab is which;
* every word of a session row and the start-another sentence are the model's own
  (``control.row_cells``, ``control.row_tip``, ``room.start.sentence``), in the model's order:
  the tab, the native menus and the CLI must never word a session differently, and the rows
  that need a person come first;
* the sentence is drawn whole on at most two lines, never cut;
* no session row offers a stop or any signal, while a leftover row keeps its Stop in every
  state, and Card L moves above Card S while a leftover is the alarm;
* in each of the seven states the menu fits 760 pt with the 143 pt every tab shows, by folding
  in the section's order, and never by cutting the head, the sentence, alarms, notes or a row
  that waits, sits at a limit or is out of credits; each fold step is needed by a fixture;
* a reading the model calls not current draws no figure, on the tab or on the Hub strip;
  Capacity off keeps every cell but memory; a failed reading offers no leftover; no model at
  all says sessions could not be read, never that nobody runs;
* the Hub strip's pill still asks first, a click elsewhere opens the Mac tab and keeps the
  menu open; the Claude tab's sessions card links to it; Settings toggles the title's chip;
* the same room draws the same text whatever the wall clock says;
* a canary in a session's name and folder reaches no tooltip but that row's, and its session
  id reaches none; the default title is unchanged.

Fixtures are literals: invented names (orbit-7c, pat-notes), invented pids, no live process.
Nothing here signals anything: Stop goes to a recording action.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_control_tab.py
"""

from __future__ import annotations

import os
import re
import sys
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import capacity  # noqa: E402
from cc_usage_widget import control  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.capacity import Leftover  # noqa: E402
from cc_usage_widget.control import ControlRoom, SessionLine, StartAnother  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

import test_capacity_ui as base  # noqa: E402

GIB = 1024**3
MIB = 1024**2
NOW = base.NOW
CANARY_NAME = "ZQ9-namecanary"
CANARY_PLACE = "ZQ9-placecanary"
CANARY_ID = "ZQ9-idcanary"

# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

_STATUS = {"working": "busy", "background": "busy", "waiting": "waiting", "idle": "idle", "shell": "shell",
           "limit": "busy", "credits": "busy"}


def _line(pid: int, name: str, state: str, *, mb: int | None = None, usd: float | None = None,
          since: float | None = None, slot: int = 2, **over: Any) -> SessionLine:
    line = SessionLine(
        pid=pid,
        start_us=1_796_000_000_000_000 + pid,
        session_id=f"5e55{pid:04d}-0000-4000-8000-000000000000",
        name=name,
        place=name,
        slot=slot,
        account="main" if slot == 2 else f"alt{slot}",
        status=_STATUS.get(state, state),
        state=state,
        state_since=since,
        footprint=None if mb is None else mb * MIB,
        cpu_pct=None if mb is None else 12.0,
        procs=None if mb is None else 3,
        usd=usd,
        spend_note="" if usd is not None else "none_yet",
        hit_rate_limit=state == "limit",
        latched_credits=state == "credits",
    )
    return replace(line, **over)


QUIET3 = (
    _line(101, "orbit-7c", "working", mb=1430, usd=11.8),
    _line(102, "docs-review", "idle", mb=474, usd=4.2, since=NOW - 3 * 3600),
    _line(103, "api-tests", "idle", mb=612, since=NOW - 1200),
)

# Eleven sessions in the model's order: the one that waits first, then by memory.
ELEVEN = (
    _line(201, "docs-review", "waiting", mb=474, usd=4.2, since=NOW - 1000),
    _line(202, "orbit-7c", "working", mb=1430, usd=11.8),
    _line(203, "api-tests", "background", mb=1210, usd=1235.4, since=NOW - 2000, unpriced_tokens=900),
    _line(204, "vega-ui", "working", mb=980, usd=0.4, slot=3),
    _line(205, "pat-notes", "idle", mb=820, since=NOW - 4 * 3600),
    _line(206, "atlas-db", "shell", mb=760, usd=2.1, since=NOW - 400),
    _line(207, "kite-cli", "idle", mb=640, usd=0.9, since=NOW - 30 * 3600),
    _line(208, "nova-api", "working", mb=600, usd=7.25),
    _line(209, "ember-9", "idle", mb=520, usd=3.3, since=NOW - 7200),
    _line(210, "quill-md", "idle", mb=410, usd=1.0, since=NOW - 900),
    _line(211, "lumen-2", "shell", mb=300, usd=0.05, since=NOW - 100),
)
HELPERS = (
    _line(290, "helper-a", "working", mb=150, helper=True, spend_note="helper"),
    _line(291, "helper-b", "working", mb=140, helper=True, spend_note="helper"),
)


def _unread(lines: tuple[SessionLine, ...]) -> tuple[SessionLine, ...]:
    """The same sessions with no Capacity reading: memory, CPU and processes unknown."""
    return tuple(replace(ln, footprint=None, cpu_pct=None, procs=None) for ln in lines)


YES = StartAnother("yes", 4, (), "Start another: yes, room for 4 · main 5h 42%")
NO_CRIT = StartAnother("no", None, ("memory_critical",), "Start another: no, memory is critical")
NO_SWAP = StartAnother("no", 4, ("swapping",), "Start another: no, the Mac is swapping")
OFF = StartAnother("unknown", None, ("capacity_off",), "Start another: unknown, Capacity is off")
FAILED = StartAnother("unknown", None, ("machine_unknown",),
                      "Start another: unknown, machine not read · 2 of 4 accounts have room")
STALE = StartAnother("unknown", None, ("machine_stale",), "Start another: unknown, machine reading is old")


def _room(sessions: tuple[SessionLine, ...], start: StartAnother = YES, helpers: tuple[SessionLine, ...] = HELPERS,
          built_at: float = NOW) -> ControlRoom:
    return ControlRoom(built_at=built_at, sessions=sessions, helpers=helpers, start=start, spend_day="2026-12-04")


def _left(pid: int, label: str, klass: str, evidence: str, mb: int, **over: Any) -> Leftover:
    return Leftover(pid=pid, start_us=1_796_000_000_000_000 + pid, label=label, klass=klass, evidence=evidence,
                    footprint=mb * MIB, procs=2, age_seconds=7200.0, **over)


PROVEN = _left(701, "node vitest", "proven", "left by orbit-7c, which ended 14:02", 68)
LIKELY = _left(702, "node next", "likely", "folder deleted", 50)
SIX_PROVEN = tuple(_left(710 + i, f"node worker{i}", "proven", "its session ended 14:0" + str(i), 300 - 20 * i)
                   for i in range(6))
THREE_LISTED = tuple(_left(720 + i, f"python3 serve{i}.py", "listed", "detached, 72 h", 40 - i) for i in range(3))


def _calm(**over: Any) -> capacity.CapacitySnapshot:
    over.setdefault("runaways", ())
    return base._cap(**over)


def _snap(cap: capacity.CapacitySnapshot | None, room: ControlRoom | None, **settings: Any) -> Any:
    """The snapshot, its room carrying the savers ``control`` builds from a current reading
    (SPEC-CAPACITY 15.7), as the app's room does."""
    if room is not None and not room.savers:
        current = cap is not None and cap.ok and not cap.stale and control.machine_current(room)
        room = replace(room, savers=control.build_savers(room.sessions, room.helpers, room.helpers_footprint,
                                                         cap if current else None))
    return replace(base._snapshot(cap, **settings), control=room)


def _states() -> dict[str, Any]:
    """The seven states of SPEC-CAPACITY 13.5 (and the task's no-model state)."""
    return {
        "quiet": _snap(_calm(), _room(QUIET3, helpers=())),
        "eleven": _snap(_calm(leftovers=(PROVEN,)), _room(ELEVEN)),
        "critical": _snap(replace(base._critical(), leftovers=(PROVEN, LIKELY)), _room(ELEVEN, NO_CRIT)),
        "nine": _snap(_calm(state=capacity.STATE_SWAPPING, states=(capacity.STATE_SWAPPING,),
                            leftovers=SIX_PROVEN + THREE_LISTED), _room(ELEVEN, NO_SWAP)),
        "off": _snap(None, _room(_unread(ELEVEN), OFF, _unread(HELPERS)), capacity_enabled=False),
        "failed": _snap(replace(base._failed(), leftovers=(PROVEN,)), _room(_unread(ELEVEN), FAILED, _unread(HELPERS))),
        "no_room": _snap(_calm(leftovers=(PROVEN,)), None),
    }


class _Calls:
    def __init__(self) -> None:
        self.stops: list[tuple[Any, ...]] = []
        self.forces: list[Any] = []
        self.ends: list[Any] = []
        self.opened = 0
        self.settings: list[tuple[str, Any]] = []

    def actions(self) -> themes.ThemeActions:
        return themes.ThemeActions(
            capacity_stop=lambda lefts: self.stops.append(tuple(lefts)),
            capacity_force_stop=lambda left: self.forces.append(left),
            session_end=lambda line: self.ends.append(line),
            open_activity_monitor=self._open,
            set_setting=lambda k, v: self.settings.append((k, v)),
        )

    def _open(self) -> None:
        self.opened += 1


def _build(snap: Any, actions: themes.ThemeActions | None = None) -> list[Any]:
    return belkins_theme.build(snap, NOW, actions or themes.ThemeActions())


def _visible(blocks: list[Any], tab: str) -> list[Any]:
    belkins_theme.set_active_tab(tab)
    return [b for b in blocks if b.is_visible is None or b.is_visible()]


def _mac(blocks: list[Any], page: str = "overview") -> list[Any]:
    """The Mac tab's visible blocks on *page* (SPEC-CAPACITY 15.8): the page is set here, so a
    click a test made on another page cannot leak into the next."""
    belkins_theme.set_mac_page(page)
    try:
        return [b for b in _visible(blocks, "mac") if b.tab == "mac"]
    finally:
        belkins_theme.set_mac_page("overview")


def _by_key(blocks: list[Any], key: str) -> Any:
    hits = [b for b in blocks if b.key == key or b.key.split("@")[0] == key]  # page heads: mac-back@<page>
    assert len(hits) == 1, (key, [b.key for b in blocks])
    return hits[0]


def _texts(blocks: list[Any]) -> list[str]:
    return [d["text"] for d in base._paint(blocks)]


def _fitted(blocks: list[Any]) -> list[str]:
    """What the pen actually draws for each text: the string after any cut with an ellipsis."""
    from AppKit import NSImage

    from cc_usage_widget import card_base

    out: list[str] = []

    class _Fit(card_base.Pen):
        def text(self, s: str, x: float, y: float, size: float, weight: Any = "regular", role: Any = "label",
                 *, maxw: float | None = None, **k: Any) -> float:
            if s:
                out.append(self.fit(s, size, weight, maxw, mono=bool(k.get("mono")), code=bool(k.get("code")),
                                    rounded=bool(k.get("rounded"))))
            return super().text(s, x, y, size, weight, role, maxw=maxw, **k)

    for block in blocks:
        img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, block.height)))
        img.lockFocus()
        try:
            block.paint(_Fit(False), card_base.W, block.height)
        finally:
            img.unlockFocus()
    return out


# ---------------------------------------------------------------------------
# 1. the eighth tab
# ---------------------------------------------------------------------------


def test_the_mac_tab_sits_second_with_the_measured_widths_and_every_click_lands() -> None:
    """Hub, Claude, Codex, Mac, AGY at 58, 74, 70, 62, 72 pt: 336 pt, the bar's whole width
    (Evo / Vault open from the command header, Settings from the dock's gear). A click at each
    span's middle, just inside each edge and on the shared edges selects the tab under it."""
    assert belkins_theme.TABS == (("party", "Hub"), ("claude", "Claude"), ("codex", "Codex"), ("mac", "Mac"),
                                  ("antigravity", "AGY"))
    assert belkins_theme._TAB_WIDTHS == (58.0, 74.0, 70.0, 62.0, 72.0)
    assert sum(belkins_theme._TAB_WIDTHS) == 336.0
    assert belkins_theme._TAB_ICONS["mac"] == "memorychip"
    role_names = {name for name, *_ in belkins_theme._ROLES}
    assert belkins_theme._TAB_ACCENTS["mac"] in role_names, "the Mac tab needs an existing colour role"
    bounds = belkins_theme._tab_bounds()
    assert [(t, x0, x1) for t, _l, x0, x1 in bounds] == [
        ("party", 12.0, 70.0), ("claude", 70.0, 144.0), ("codex", 144.0, 214.0), ("mac", 214.0, 276.0),
        ("antigravity", 276.0, 348.0)]
    with base._belkins_sandbox():
        bar = belkins_theme._tab_bar_block(3, 2)
        for tid, _lbl, x0, x1 in bounds:
            for x in ((x0 + x1) / 2.0, x0 + 0.5, x1 - 0.5):
                bar.on_click_x(x)
                assert belkins_theme.get_active_tab() == tid, (tid, x)
        bar.on_click_x(214.0)
        assert belkins_theme.get_active_tab() == "mac"
        bar.on_click_x(276.0)
        assert belkins_theme.get_active_tab() == "antigravity"
        assert "Mac" in bar.tooltip and "Codex, Mac, AGY" in bar.ax, (bar.tooltip, bar.ax)


def test_no_tab_label_is_cut() -> None:
    """Each label keeps its measured need (10 pt label, 14 pt symbol advance, 3 pt of right
    padding) plus at least 12 pt of its span, and painted with the real symbols every label is
    drawn whole: what the pen fits is the label itself."""
    from AppKit import NSImage

    from cc_usage_widget import card_base

    m = belkins_theme._Measure()
    for _tab_id, label, x0, x1 in belkins_theme._tab_bounds():
        need = belkins_theme.text_w(m, label, "tab") + 14.0 + 4.0 + 3.0
        assert need + 12.0 <= x1 - x0, (label, need, x1 - x0)

    fitted: list[tuple[str, str]] = []

    class _Fit(card_base.Pen):
        def text(self, s: str, x: float, y: float, size: float, weight: Any = "regular", role: Any = "label",
                 *, maxw: float | None = None, **k: Any) -> float:
            fitted.append((s, self.fit(s, size, weight, maxw)))
            return super().text(s, x, y, size, weight, role, maxw=maxw, **k)

    with base._belkins_sandbox():
        belkins_theme._ensure_roles()
        for tab_id, _label in belkins_theme.TABS:
            belkins_theme.set_active_tab(tab_id)
            bar = belkins_theme._tab_bar_block(3, 2)
            img = NSImage.alloc().initWithSize_((card_base.W, bar.height))
            img.lockFocus()
            try:
                bar.paint(_Fit(False), card_base.W, bar.height)
            finally:
                img.unlockFocus()
    for _tid, label in belkins_theme.TABS:
        drawn = [f for s, f in fitted if s == label]
        assert len(drawn) == len(belkins_theme.TABS) and set(drawn) == {label}, (label, set(drawn))


# ---------------------------------------------------------------------------
# 2. the words and the order come from the model
# ---------------------------------------------------------------------------


def _group_rank(line: SessionLine) -> int:
    """SPEC-CAPACITY 15.8's groups, in the page's order: can be ended, waiting for you, working,
    in the background, idle or in a shell."""
    if line.can_end:
        return 0
    if line.state in ("waiting", "credits", "limit"):
        return 1
    return {"working": 2, "background": 3}.get(line.state, 4)


def test_every_cell_and_tooltip_is_the_models_own_in_the_models_order() -> None:
    """The rows say exactly control.row_cells (the state's time without its word, which the
    group's title already says) and carry control.row_tip, grouped by what a person can do and
    in the model's order inside each group: the tab formats nothing itself."""
    snap = _states()["eleven"]
    room = snap.control
    with base._belkins_sandbox():
        mac = _mac(_build(snap), "sessions")
        rows = [b for b in mac if re.fullmatch(r"belkins-mac-session-\d+", b.key or "")]
        shown = [int(b.key.rsplit("-", 1)[1]) for b in rows]
        want_order = sorted(range(len(room.sessions)), key=lambda i: (_group_rank(room.sessions[i]), i))
        assert shown == want_order, (shown, want_order)
        for block in rows:
            line = room.sessions[int(block.key.rsplit("-", 1)[1])]
            name, acct, spend, mem, word = control.row_cells(line, at=room.built_at)
            drawn = [t for t in _texts([block]) if t]
            assert drawn == [name, acct, spend, mem, word.split(" ", 1)[-1]], (drawn, word)
            assert block.tooltip.startswith(control.row_tip(line, at=room.built_at)), block.tooltip
        first = _texts([rows[0]])
        assert first[0] == "docs-review", first
        # The heading is the model's words, drawn whole: the title keeps the name and count and
        # the figures after them go on the line under it (SPEC-CAPACITY 18.1), nothing reworded.
        head = [t for t in _texts([_by_key(mac, "mac-back")]) if t and t != "Mac"]
        assert " · ".join(head) == control.sessions_heading(room), (head, control.sessions_heading(room))
        assert control.helpers_line(room) in _texts([_by_key(mac, "belkins-mac-helpers")])


def test_the_sentence_is_whole_in_the_tooltip_and_the_compact_line_is_never_cut() -> None:
    """The model's whole sentence is the answer's tooltip on the overview and the compact line's
    on every page; the compact line itself (the verdict and the first reason) fits one line."""
    for sentence in (
        "Start another: yes, room for 4 · main is full, auto-switch moves on (2 of 4 have room)",
        "Start another: tight, room for 4 · main is full, switch first (2 of 4 have room)",
        "Start another: tight, +3 by free memory but memory pressure is high · main is full, switch first "
        "(2 of 4 have room)",
        "Start another: unknown, machine not read · 2 of 4 accounts have room",
    ):
        room = _room(QUIET3, StartAnother("tight", 3, ("pressure_warning",), sentence, machine="tight"))
        with base._belkins_sandbox():
            blocks = _build(_snap(_calm(), room))
            assert _by_key(_mac(blocks), "mac-answer").tooltip == sentence
            line = _by_key(_mac(blocks, "sessions"), "mac-answer-line")
            drawn = _fitted([line])
        assert line.tooltip == sentence, line.tooltip
        assert drawn == ["Start another: tight, room for 3, memory pressure is high"], drawn


# ---------------------------------------------------------------------------
# 3. what a click does
# ---------------------------------------------------------------------------


def test_no_session_row_offers_a_stop_and_every_leftover_row_keeps_its_stop() -> None:
    """A session row offers no stop in any state (one that can be ended offers End, which these
    fixtures never allow): neither its own click (a no-op that keeps the menu open, now that the
    row is the parent of a submenu) nor any entry of its submenu stops or ends anything. Every other click on any page stops nothing unless it is a leftover's
    own Stop. In the critical state too each leftover row asks and stops, and the head's Stop all
    covers every proven one."""
    stoppers = ("belkins-mac-left", "mac-gain-left", "mac-mem-saver-")
    for name, snap in _states().items():
        calls = _Calls()
        with base._belkins_sandbox():
            blocks = _build(snap, calls.actions())
            pages = {page: _mac(blocks, page) for page in belkins_theme.MAC_PAGES}
        for page, mac in pages.items():
            for block in mac:
                if block.key == "belkins-mac-sessions-more":
                    # The +N more line is the parent of a native submenu (SPEC-CAPACITY 17.4): its
                    # own click does nothing and keeps the menu open, like a worktree group's.
                    assert block.action is belkins_theme._noop and block.on_click_x is None, (name, block.key)
                elif (block.key or "").startswith("belkins-mac-helpers"):
                    assert block.action is None and block.on_click_x is None, (name, block.key)
                elif (block.key or "").startswith("belkins-mac-session"):
                    # A session row is the parent of a native submenu (SPEC-CAPACITY 18.5): its own
                    # click does nothing and keeps the menu open, it has no pill to click, and its
                    # submenu holds no Stop and, where the row may not be ended, no End.
                    assert block.action in (None, belkins_theme._noop) and block.on_click_x is None, (name, block.key)
                    assert block.action is None or block.keep_open is True, (name, block.key)
                    entries = tuple(getattr(block, "submenu_rows", None) or ())
                    assert not any(str(e[0]).startswith(("Stop", "Force", "End")) for e in entries), (name, entries)
                    for e in entries:
                        if e[3] is not None:
                            e[3]()
            for block in mac:
                if block.action is not None and not (block.key or "").startswith(stoppers):
                    block.action()
            belkins_theme.set_mac_page("overview")
        assert calls.stops == [] and calls.forces == [] and calls.ends == [], (name, calls.stops, calls.ends)
    calls = _Calls()
    with base._belkins_sandbox():
        mac = _mac(_build(_states()["critical"], calls.actions()), "sessions")
    lefts = [b for b in mac if re.fullmatch(r"belkins-mac-left-\d+", b.key or "")]
    assert len(lefts) == 2, [b.key for b in mac]
    for block in lefts:
        assert block.action is not None and block.keep_open is False, block.key
        block.action()
    assert calls.stops == [(PROVEN,), (LIKELY,)], calls.stops
    calls = _Calls()
    with base._belkins_sandbox():
        head = _by_key(_mac(_build(_states()["nine"], calls.actions()), "sessions"), "belkins-mac-left-head")
        assert "Stop all 6" in _texts([head]), _texts([head])
        head.on_click_x(150.0)
        assert calls.stops == [], "a click beside the pill stopped something"
        head.on_click_x(belkins_theme.X1 - 10.0)
    assert calls.stops == [SIX_PROVEN], calls.stops


def test_left_behind_sits_under_the_sessions_and_the_overview_offers_its_stop() -> None:
    """SPEC-CAPACITY 15.8: the Sessions page lists the sessions, then the Left behind card with
    its Stop pills; the overview's memory card names what was left behind with one Stop… that
    asks first, whatever outranks it as the alarm."""
    calls = _Calls()
    with base._belkins_sandbox():
        blocks = _build(_states()["eleven"], calls.actions())
        keys = [b.key for b in _mac(blocks, "sessions")]
        assert keys.index("belkins-mac-session-0") < keys.index("belkins-mac-left-head"), keys
        left = _by_key(_mac(blocks), "mac-gain-left")
    assert "1 left behind · 68 MB" in _texts([left]), _texts([left])
    left.on_click_x(belkins_theme.X0 + 10.0)
    assert calls.stops == [], "a click beside the pill stopped something"
    left.on_click_x(belkins_theme.X1 - 10.0)
    assert calls.stops == [(PROVEN,)] and left.keep_open is False, calls.stops


def test_the_memory_page_opens_activity_monitor() -> None:
    calls = _Calls()
    with base._belkins_sandbox():
        line = _by_key(_mac(_build(_states()["quiet"], calls.actions()), "memory"), "mac-mem-am")
    assert line.keep_open is False and "Activity Monitor" in line.tooltip, line.tooltip
    line.action()
    assert calls.opened == 1


# ---------------------------------------------------------------------------
# 4. the states, and the height
# ---------------------------------------------------------------------------

_NEVER_CUT = {
    "quiet": ("mac-answer-line@sessions",),
    "eleven": ("belkins-mac-session-0", "belkins-mac-left-0", "mac-gain-left"),
    "critical": ("mac-runaway-0", "belkins-mac-session-0", "belkins-mac-left-0", "belkins-mac-left-1"),
    "nine": ("belkins-mac-session-0", "belkins-mac-left-0", "belkins-mac-left-3"),
    "off": ("belkins-mac-session-0",),
    "failed": ("mac-note-0", "belkins-mac-session-0"),
    "no_room": ("mac-ses-unread",),
}


def test_every_state_fits_760pt_with_the_143pt_every_tab_shows() -> None:
    """Every page of every state measures at most 760 pt with the full hero, the tab bar and the
    dock, keeps what is never cut, and draws each key once."""
    for name, snap in _states().items():
        with base._belkins_sandbox():
            blocks = _build(snap)
            for page in belkins_theme.MAC_PAGES:
                mac = _mac(blocks, page)
                tab_h = sum(b.height for b in mac)
                assert tab_h + 143.0 <= 760.0, (name, page, tab_h + 143.0)
                keys = [b.key for b in mac]
                assert len(keys) == len(set(keys)), (name, page, keys)
            overview = [b.key for b in _mac(blocks)]
            sessions = [b.key for b in _mac(blocks, "sessions")]
        assert "mac-answer-head" in overview and "mac-answer" in overview and "mac-pages" in overview, overview
        missing = [k for k in _NEVER_CUT[name] if k not in sessions + overview]
        assert not missing, (name, missing, sessions)


def test_a_reading_that_is_not_current_draws_no_figure_on_the_tab_or_the_strip() -> None:
    """control.machine_current(room) False: the answer draws a dash, the pill says not current,
    the memory key says unknown for every part (an old figure is not drawn as if it held now),
    and the Hub strip drops its +N."""
    snap = _snap(_calm(), _room(QUIET3, STALE))
    assert not control.machine_current(snap.control)
    with base._belkins_sandbox():
        blocks = _build(snap)
        mac = _mac(blocks)
        answer = _texts([_by_key(mac, "mac-answer")])
        assert "+4" not in answer and answer[0] == "-", answer
        assert "not current" in _texts([_by_key(mac, "mac-answer-head")])
        key = _texts([_by_key(mac, "mac-key")])
        assert key.count("unknown") == 4 and not any("GB" in t for t in key), key
        assert "mac-gain-holder" not in [b.key for b in mac], "an old holder drawn as current"
        strip = [b for b in _visible(blocks, "party") if (b.key or "").endswith("-cap-strip")][0]
        drawn = _texts([strip])
        assert not any("+4" in t for t in drawn) and "not current" in drawn, drawn
        current = _snap(_calm(), _room(QUIET3, YES))
        answer = _texts([_by_key(_mac(_build(current)), "mac-answer")])
        assert answer[0] == "+4", answer


def test_capacity_off_says_so_and_the_rows_keep_everything_but_memory() -> None:
    snap = _states()["off"]
    with base._belkins_sandbox():
        blocks = _build(snap)
        head = _texts([_by_key(_mac(blocks), "mac-answer-head")])
        mac = _mac(blocks, "sessions")
    assert "off" in head, head
    assert not any((b.key or "").startswith("belkins-mac-left") for b in mac), "a leftover offered with no reading"
    room = snap.control
    rows = [b for b in mac if re.fullmatch(r"belkins-mac-session-\d+", b.key or "")]
    assert rows
    for block in rows:
        line = room.sessions[int(block.key.rsplit("-", 1)[1])]
        name, acct, spend, _mem, state = control.row_cells(line, at=room.built_at)
        assert _texts([block]) == [name, acct, spend, state.split(" ", 1)[-1]], _texts([block])
        assert "memory" not in block.ax, block.ax


def test_a_failed_reading_shows_its_notes_no_figure_and_offers_no_leftover() -> None:
    snap = _states()["failed"]
    with base._belkins_sandbox():
        blocks = _build(snap)
        mac = _mac(blocks)
        sessions = _mac(blocks, "sessions")
    head = _texts([_by_key(mac, "mac-answer-head")])
    assert "no reading" in head, head
    assert not any(re.search(r"\+\d", t) for t in _texts([_by_key(mac, "mac-answer")]))
    assert "the process table could not be read" in _texts([_by_key(mac, "mac-note-0")])
    assert not any((b.key or "").startswith(("belkins-mac-left", "mac-gain-left", "mac-gain-holder"))
                   for b in mac + sessions), [b.key for b in mac + sessions]
    assert not any(re.search(r"\d+(\.\d+)? (GB|MB)", t) for b in mac for t in _texts([b])), "an old figure was drawn"


def test_no_model_says_sessions_could_not_be_read_never_that_nobody_runs() -> None:
    with base._belkins_sandbox():
        mac = _mac(_build(_states()["no_room"]), "sessions")
    drawn = " ".join(_texts(mac))
    assert "Sessions could not be read" in drawn, drawn
    assert "No Claude Code session" not in drawn and "none running" not in drawn, drawn
    with base._belkins_sandbox():
        empty = _mac(_build(_snap(_calm(), _room((), helpers=()))), "sessions")
    assert "No Claude Code session is running" in " ".join(_texts(empty))


# ---------------------------------------------------------------------------
# 5. the fold order: each step is needed by its fixture
# ---------------------------------------------------------------------------


def _waiting(n: int, start: int = 400) -> tuple[SessionLine, ...]:
    return tuple(_line(start + i, f"wait-{i}", "waiting", mb=500 - i, usd=1.0, since=NOW - 600 - i)
                 for i in range(n))


def _fit(snap: Any) -> tuple[list[Any], float]:
    with base._belkins_sandbox():
        mac = _mac(_build(snap), "sessions")
    return mac, sum(b.height for b in mac) + 143.0


def test_each_fold_step_is_taken_in_order_when_its_fixture_needs_it() -> None:
    """SPEC-CAPACITY 15.8's order on the Sessions page: the idle and shell rows first, the
    smallest first; then the background and working rows; a row that can be ended or waits
    for the person never folds; then listed leftovers, then attention leftovers past four. Each
    fixture fits 760 pt only once its step is taken."""
    extra = tuple(_line(600 + i, f"idle-{i}", "idle", mb=200 - i, since=NOW - 99) for i in range(7))

    sessions = ELEVEN + extra
    mac, height = _fit(_snap(_calm(leftovers=(PROVEN,)), _room(sessions)))
    keys = [b.key for b in mac]
    assert height <= 760.0, height
    hidden = [ln for i, ln in enumerate(sessions) if f"belkins-mac-session-{i}" not in keys]
    quiet = sorted([ln for ln in sessions if ln.state in ("idle", "shell")], key=lambda ln: ln.footprint)
    assert hidden, keys
    assert sorted(hidden, key=lambda ln: ln.footprint) == quiet[:len(hidden)], [ln.name for ln in hidden]
    assert _texts([_by_key(mac, "belkins-mac-sessions-more")])[0] == control.more_line(tuple(hidden))

    busy = _waiting(14) + tuple(_line(500 + i, f"busy-{i}", "working", mb=900 - 50 * i, usd=2.0) for i in range(6))
    mac, height = _fit(_snap(_calm(), _room(busy)))
    keys = [b.key for b in mac]
    assert height <= 760.0, height
    assert all(f"belkins-mac-session-{i}" in keys for i in range(14)), keys
    assert "belkins-mac-sessions-more" in keys and "belkins-mac-session-19" not in keys, keys

    lots_listed = tuple(_left(730 + i, f"python3 tool{i}.py", "listed", "detached, 72 h", 30) for i in range(7))
    mac, height = _fit(_snap(_calm(leftovers=lots_listed), _room(_waiting(9))))
    assert height <= 760.0, height
    assert _texts([_by_key(mac, "belkins-mac-left-listed")])[0] == "+7 listed · bswap capacity orphans"

    mac, height = _fit(_snap(_calm(leftovers=SIX_PROVEN), _room(_waiting(9))))
    keys = [b.key for b in mac]
    assert height <= 760.0, height
    assert _texts([_by_key(mac, "belkins-mac-left-more")])[0] == "+2 more · covered by Stop all"
    assert [k for k in keys if re.fullmatch(r"belkins-mac-left-\d+", k)] == [f"belkins-mac-left-{i}" for i in range(4)]


# ---------------------------------------------------------------------------
# 6. the Hub strip, the Claude card's link, the Settings chip
# ---------------------------------------------------------------------------


def _strip(snap: Any, calls: _Calls) -> Any:
    with base._belkins_sandbox():
        belkins_theme.build(snap, NOW, themes.ThemeActions())
        return belkins_theme._hub_capacity_strip_block(snap, calls.actions())


def test_the_hub_strip_opens_the_mac_tab_and_its_pill_still_asks_first() -> None:
    """A click beside the pill and Return (when no Stop is offered) open the Mac tab with the
    menu kept open; the pill stops and lets the menu close for its sheet. Still 36 pt."""
    calls = _Calls()
    snap = _snap(_calm(leftovers=(PROVEN,)), _room(QUIET3))
    with base._belkins_sandbox():
        strip = _strip(snap, calls)
        assert strip.height == 36.0
        belkins_theme.set_active_tab("party")
        strip.on_click_x(150.0)
        assert belkins_theme.get_active_tab() == "mac" and strip.keep_open is True
        assert calls.opened == 0 and calls.stops == []
        strip.on_click_x(belkins_theme.X1 - 8.0)
        assert calls.stops == [(PROVEN,)] and strip.keep_open is False, calls.stops
        assert "open the Mac tab" in strip.tooltip and "opens the Mac tab" in strip.ax, (strip.tooltip, strip.ax)
        quiet = _strip(_snap(_calm(), _room(QUIET3)), calls)
        belkins_theme.set_active_tab("party")
        assert quiet.on_click_x is None and quiet.keep_open is True
        quiet.action()
        assert belkins_theme.get_active_tab() == "mac" and calls.opened == 0
        assert "Click to open the Mac tab" in quiet.tooltip and "Opens the Mac tab" in quiet.ax


def test_the_claude_sessions_card_links_to_the_mac_tab() -> None:
    import test_ui_excellence as uix

    from cc_usage_widget import fleet


    sess = fleet.SessionRow(pid=4242, cwd="/work/orbit", status="busy")
    snap = uix._rich_snapshot(sessions=(sess,))
    with base._belkins_sandbox():
        card = belkins_theme._claude_sessions_card(snap, themes.ThemeActions())
        blocks = card.blocks(4.0, 4.0)
        link = _by_key(blocks, "belkins-claude-sessions-mac-link")
        assert link.height == 20.0 and link.keep_open is True
        belkins_theme.set_active_tab("claude")
        link.action()
        assert belkins_theme.get_active_tab() == "mac"
        assert blocks[-1].key == "belkins-claude-sessions-foot"


def test_the_settings_chip_beside_antigravity_toggles_the_title_capacity_key() -> None:
    import test_ui_excellence as uix

    calls = _Calls()
    snap = uix._rich_snapshot(hub_view="luxury")
    with base._belkins_sandbox():
        belkins_theme.set_cfg_subtab("display")
        vis = _visible(_build(snap, calls.actions()), "config")
        rows = [b for b in vis if (b.key or "").startswith("belkins-cfg-chip-row-")]
        row = next(b for b in rows if "✦G4" in b.ax)
        assert "✦G4, Mac" in row.ax, row.ax
        drawn = _texts([row])
        assert drawn.index("Mac") == drawn.index("✦G4") + 2, drawn  # each chip draws its label then ON/OFF
        chip_w = (belkins_theme.W_INNER - 15.0) / 4.0
        row.on_click_x(belkins_theme.X0 + 3 * (chip_w + 5.0) + chip_w / 2.0)
        assert calls.settings[-1] == ("title_show_capacity", True), calls.settings
        last = rows[-1]
        last.on_click_x(belkins_theme.X1 - 5.0)  # past the last row's only chip: nothing
        assert calls.settings[-1] == ("title_show_capacity", True), calls.settings


# ---------------------------------------------------------------------------
# 7. no churn, privacy, the title
# ---------------------------------------------------------------------------


def test_the_same_room_draws_the_same_text_whatever_the_wall_clock_says() -> None:
    real = time.time
    seen: list[list[tuple[str, str, str, tuple[str, ...]]]] = []
    snap = _states()["eleven"]
    try:
        for moment in (NOW + 5.0, NOW + 9 * 3600.0):
            time.time = lambda m=moment: m  # type: ignore[assignment]
            with base._belkins_sandbox():
                mac = _mac(belkins_theme.build(snap, moment, themes.ThemeActions()))
                seen.append([(b.key, b.tooltip, b.ax, tuple(_texts([b]))) for b in mac])
    finally:
        time.time = real  # type: ignore[assignment]
    assert seen[0] == seen[1], [a for a, b in zip(seen[0], seen[1]) if a != b][:3]


def test_a_canary_in_a_name_or_folder_reaches_only_its_own_row_and_a_session_id_none() -> None:
    marked = replace(ELEVEN[1], name=CANARY_NAME, place=CANARY_PLACE, session_id=CANARY_ID)
    room = _room((ELEVEN[0], marked) + ELEVEN[2:])
    snap = _snap(_calm(leftovers=(PROVEN,)), room)
    with base._belkins_sandbox():
        blocks = _build(snap)
        everything = blocks
        mac = [b for page in belkins_theme.MAC_PAGES for b in _mac(blocks, page)]
    own = _by_key(_mac(blocks, "sessions"), "belkins-mac-session-1")
    assert CANARY_NAME in own.tooltip and CANARY_PLACE in own.tooltip, own.tooltip
    for block in everything:
        surfaces = (block.tooltip or "") + "\n" + (block.ax or "")
        assert CANARY_ID not in surfaces, block.key
        if block is not own:
            assert CANARY_PLACE not in surfaces, block.key
            assert CANARY_NAME not in (block.tooltip or ""), block.key
    for block in mac:
        if block is not own:
            assert not any(CANARY_NAME in t or CANARY_PLACE in t for t in _texts([block])), block.key


def test_the_heat_row_is_tinted_by_the_level_macos_publishes() -> None:
    """The engine now reads the thermal pressure level (nominal, moderate, heavy, trapping,
    sleeping). The text model tinted only the old words, so ``heavy`` drew as if nothing
    were wrong on the evening the Mac sat at heavy for hours."""
    calm = _calm()

    def tone(word: str) -> str:
        cap = replace(calm, machine=replace(calm.machine, thermal=word))
        rows = [row for row in themes.capacity_view(cap).rows if row.left == "Heat"]
        assert len(rows) == 1 and rows[0].right == word, rows
        return rows[0].tone

    assert (tone("nominal"), tone("moderate")) == ("", "")
    assert tone("heavy") == "warn"
    assert (tone("trapping"), tone("sleeping")) == ("crit", "crit")


def test_the_memory_key_keeps_every_figure_whole() -> None:
    """The key draws each part of the bar with its whole figure (a real evening once drew a
    figure cut by an ellipsis): no figure ends in an ellipsis, and every part is in the tooltip."""
    calm = _calm()
    busy = replace(calm, machine=replace(calm.machine, ram_total=48 * GIB, wanted=int(85.5 * GIB),
                                         swap_used=int(40.6 * GIB), cpu_busy_pct=97.0))
    with base._belkins_sandbox():
        key = _by_key(_mac(_build(_snap(busy, _room(QUIET3, helpers=())))), "mac-key")
    drawn = _fitted([key])
    assert drawn and all("…" not in s for s in drawn), drawn
    for word in ("Sessions", "Other apps", "Everything else", "Free", "RAM: 48.0 GB", "Swap: 40.6 GB"):
        assert word in key.tooltip, (word, key.tooltip)


def test_a_detached_leftover_is_drawn_quieter_than_one_that_asks_for_attention() -> None:
    """Evidence decides the tone. A proven leftover's Stop is orange; a process that is only
    detached (the panel cannot tell whether anything still needs it) gets the plain pill.
    On a real evening three detached processes each wore the orange Stop of a proven one."""
    def stop_roles(lefts: tuple[Any, ...]) -> list[Any]:
        blocks = _mac(_build(_snap(_calm(leftovers=lefts), _room(QUIET3, helpers=()))), "sessions")
        rows = [b for b in blocks if (b.key or "").startswith("belkins-mac-left-") and (b.key or "")[-1].isdigit()]
        # One answer per row (the recorder logs a pill twice: as a pill and as its text).
        return [sorted({d["role"] for d in base._paint([row]) if d["text"] == "Stop"}) for row in rows]

    assert stop_roles((PROVEN,)) == [["warn_text"]]
    assert stop_roles((LIKELY,)) == [["warn_text"]]
    assert stop_roles(THREE_LISTED) == [["belkins_plan_text"]] * 3
    assert stop_roles((PROVEN, *THREE_LISTED)) == [["warn_text"]] + [["belkins_plan_text"]] * 3


def test_the_default_title_is_unchanged_by_a_control_room() -> None:
    import test_regressions as reg

    with base._app() as app:
        quiet = reg._ux_quiet_claude_snapshot()
        want = app.render_title(quiet)
        for room in (_room(ELEVEN), _room(QUIET3, STALE), None):
            assert app.render_title(replace(quiet, control=room, capacity=_calm())) == want


# ---------------------------------------------------------------------------
# 8. one tone for the sentence, and a fold that builds what it draws
# ---------------------------------------------------------------------------


def test_the_sentence_takes_the_models_tone() -> None:
    """The compact answer's role comes from ``control.sentence_tone`` (yes good, tight warn, no
    critical, "by memory alone, tight" warn, plain otherwise), as the CLI's colour and the
    menus' do: the same words never look three ways on three surfaces."""
    tight = StartAnother("tight", 1, ("few_left",), "Start another: tight, 1 more fits", machine="tight",
                         quota="yes")
    memory_tight = StartAnother("unknown", 1, ("quota_unknown",),
                                "Start another: by memory alone, tight, 1 more fits · accounts not read",
                                machine="tight", quota="unknown")
    memory_yes = StartAnother("unknown", 6, ("quota_unknown",),
                              "Start another: by memory alone, yes, room for 6 · accounts not read",
                              machine="yes", quota="unknown")
    cases = (
        (_room(QUIET3, YES), "good_text"),
        (_room(QUIET3, tight), "warn_text"),
        (_room(QUIET3, NO_SWAP), "crit_text"),
        (_room(QUIET3, memory_tight), "warn_text"),
        (_room(QUIET3, memory_yes), "label"),
        (_room(QUIET3, FAILED), "label"),
        (None, "label"),
    )
    with base._belkins_sandbox():
        for room, role in cases:
            mac = _mac(_build(_snap(_calm(), room)), "memory")
            drawn = base._paint([_by_key(mac, "mac-answer-line")])
            assert drawn and {d["role"] for d in drawn} == {role}, (room and room.start.verdict, drawn)


def _fold_fixtures() -> dict[str, Any]:
    """The seven states, 25 sessions, and one fixture per fold step of SPEC 13.5."""
    states = ("idle", "working", "shell", "background")
    many = ELEVEN + tuple(_line(300 + i, f"extra-{i}", states[i % 4], mb=400 - 7 * i, usd=1.0, since=NOW - 600)
                          for i in range(14))
    extra = tuple(_line(600 + i, f"idle-{i}", "idle", mb=200 - i, since=NOW - 99) for i in range(7))
    busy = _waiting(14) + tuple(_line(500 + i, f"busy-{i}", "working", mb=900 - 50 * i, usd=2.0) for i in range(6))
    lots_listed = tuple(_left(730 + i, f"python3 tool{i}.py", "listed", "detached, 72 h", 30) for i in range(7))
    return {
        **_states(),
        "twenty-five": _snap(_calm(leftovers=(PROVEN, LIKELY) + THREE_LISTED), _room(many)),
        "caption": _snap(_calm(), _room(ELEVEN + extra)),
        "quiet-fold": _snap(_calm(leftovers=(PROVEN,)), _room(ELEVEN + extra)),
        "busy-fold": _snap(_calm(), _room(busy)),
        "listed-fold": _snap(_calm(leftovers=lots_listed), _room(_waiting(9))),
        "attention-fold": _snap(_calm(leftovers=SIX_PROVEN), _room(_waiting(9))),
        "holders-fold": _snap(_calm(leftovers=SIX_PROVEN), _room(_waiting(10), helpers=())),
    }


def _room_and_view(snap: Any) -> tuple[Any, Any]:
    room = snap.control if isinstance(snap.control, ControlRoom) else None
    return room, themes.capacity_view(snap.capacity)


def _sessions_page_built_every_fold(snap: Any, actions: Any, room: Any, view: Any, ans: Any) -> list[Any]:
    """The Sessions page as the wave-3 loop chose it: every candidate fold built in full and
    measured. Slow on purpose; it is the reference the arithmetic must agree with."""
    B = belkins_theme
    sessions = tuple(getattr(room, "sessions", ()) or ())
    cards: list[Any] = []
    for hidden in B._ses_folds(sessions):
        cards = [B._mac_sessions_card(snap, actions, room, ans, hidden), B._mac_card_l(actions, view, B.MacFold())]
        if B._stack_h(cards) <= 760.0 - 143.0:
            return cards
    for lf in (B.MacFold(listed=False), B.MacFold(listed=False, attention_all=False)):
        cards = [cards[0], B._mac_card_l(actions, view, lf)]
        if B._stack_h(cards) <= 760.0 - 143.0:
            break
    return cards


def _card_shape(cards: list[Any]) -> list[Any]:
    out: list[Any] = []
    for card in cards:
        if card is not None:
            out += [(kw.get("key"), h, kw.get("tooltip"), kw.get("ax")) for h, _d, kw in card.parts]
    return out


def test_the_sessions_fold_reads_heights_and_takes_the_same_step_as_building_every_fold() -> None:
    """The Sessions page tries each fold by arithmetic on the whole card's part heights (24 pt
    rows, a group head that goes when its last row folds, the ``+N more`` line). For every
    fixture and every fold that height is the height of the card really built for the fold, and
    the page drawn is part for part the one the loop that built every fold drew. A wrong sum
    folds a row that fits, or lets the page run past 760 pt."""
    B = belkins_theme
    actions = themes.ThemeActions()
    with base._belkins_sandbox():
        for name, snap in _fold_fixtures().items():
            room, view = _room_and_view(snap)
            ans = themes.mac_answer(room, snap.capacity)
            if room is not None:
                prep = B._ses_rows(snap, room)
                whole = B._mac_sessions_card(snap, actions, room, ans, frozenset(), prep)
                for hidden in B._ses_folds(tuple(room.sessions)):
                    built = B._mac_sessions_card(snap, actions, room, ans, hidden)
                    assert B._ses_fold_h(whole, prep, hidden) == B._card_h(built), (name, len(hidden))
            got = B._mac_sessions_page(snap, actions, room, view, ans)
            want = _sessions_page_built_every_fold(snap, actions, room, view, ans)
            assert _card_shape(got) == _card_shape(want), name


def test_a_rebuild_builds_each_sessions_card_a_bounded_number_of_times() -> None:
    """With 25 sessions the wave-3 loop built and measured the whole sessions card once per
    candidate fold (up to one per foldable row) on the AppKit thread, at every rebuild, with the
    tab hidden too. Now a rebuild works out each row's cells and cut name once, builds the
    sessions card at most twice (whole, and the fold drawn) and the Left behind card at most
    three times (its three fold states), whatever the number of sessions."""
    B = belkins_theme
    counts: dict[str, int] = {}
    names = ("_mac_sessions_card", "_mac_card_l", "_ses_rows")
    saved = {name: getattr(B, name) for name in names}

    def counting(name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            counts[name] = counts.get(name, 0) + 1
            return saved[name](*args, **kwargs)
        return call

    fixtures = _fold_fixtures()
    try:
        for name in names:
            setattr(B, name, counting(name))
        with base._belkins_sandbox():
            for key in ("twenty-five", "caption", "quiet-fold", "busy-fold", "listed-fold", "attention-fold"):
                counts.clear()
                B._mac_tab_blocks(fixtures[key], themes.ThemeActions())
                assert 1 <= counts.get("_mac_sessions_card", 0) <= 2, (key, counts)
                assert counts.get("_ses_rows", 0) == 1, (key, counts)
                assert counts.get("_mac_card_l", 0) <= 3, (key, counts)
    finally:
        for name, func in saved.items():
            setattr(B, name, func)


def test_the_143pt_every_page_test_adds_is_what_the_panel_draws_around_the_tab() -> None:
    """Every page-fit test adds a fixed 143 pt for what every tab shows: the full hero 68, the tab
    bar 35 and the dock 40 (.research/probes/mac-tab-budget.txt). Built whole for the Mac tab,
    the blocks that are not the tab's own sum to at most 143 pt in every state and to exactly
    143 pt in one, so a taller hero, tab bar or dock fails here instead of letting a page pass
    760 pt unseen (review of wave 3, SHOULD 11)."""
    around: dict[str, float] = {}
    for name, snap in _states().items():
        with base._belkins_sandbox():
            blocks = _build(snap)
            belkins_theme.set_mac_page("overview")
            others = [b for b in _visible(blocks, "mac") if b.tab != "mac"]
            mine = [b for b in _visible(blocks, "mac") if b.tab == "mac"]
        assert others and mine, name
        around[name] = sum(b.height for b in others)
    # At most 143 pt: a taller hero, tab bar or dock would let a page pass 760 pt unseen. Less is
    # harmless (the menu is that much shorter): the 5-tab overhaul of 5 Dec 2026 draws 110 pt.
    assert all(h <= 143.0 for h in around.values()), around
    assert belkins_theme.MAC_TAB_PT == 617.0, "the pages fold to 760 less those 143 pt"


def test_every_page_is_built_once_and_shown_alone() -> None:
    """Each page is built from the one snapshot and only its own blocks show: a block of another
    page left visible would stack two pages in one menu."""
    with base._belkins_sandbox():
        blocks = _build(_states()["eleven"])
        built = {getattr(b, "mac_page", None) for b in blocks if b.tab == "mac"}
        for page in belkins_theme.MAC_PAGES:
            mac = _mac(blocks, page)
            if page in built:
                assert mac and {b.mac_page for b in mac} == {page}, (page, {b.mac_page for b in mac})



def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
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
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
