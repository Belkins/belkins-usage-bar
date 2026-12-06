"""Quit and Restart on the Memory page, and each app's six-hour line (SPEC-CAPACITY 16.3, Drawn).

What these tests hold, and why each matters:

* a holder row carries only the pills its offer allows: a Restart… drawn for an app the engine
  refused to restart would send a request the engine has already said no to, and the person
  would read the refusal as a fault of the panel;
* a system process never carries a pill, whatever the offers say: the panel cannot quit macOS
  and must not look as if it could;
* an app that is not offered carries no pill, and its tooltip says why in the offer's own words:
  a row that silently lacks a button reads as a bug;
* a click on a pill sends exactly the offer of the snapshot that drew the row, and nothing is
  kept in view state: a Quit sent with another app's identity quits the wrong app;
* the six-hour line is drawn only from measured points (one point is not a line; a minute not
  read is a gap, never a zero or a guessed slope): a made-up point is a figure nobody measured;
* the overview keeps its one ``Holding most`` line, one filled button per screen still holds, and
  the Memory page fits 760 pt in every state by folding the lines first, never by shrinking a
  row or its type.

Fixtures are literals with invented names and identities (``com.example.*``); every action is a
recording stand-in. Nothing here quits, opens or signals anything.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_apps_view.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import capacity, card_base  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.apps import AppOffer as Offer  # noqa: E402
from cc_usage_widget.capacity import SystemProc, ToolGroup  # noqa: E402
from cc_usage_widget.themes import belkins as B  # noqa: E402

import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402
import test_mac_widget as mw  # noqa: E402

MIB = 1024**2
GIB = 1024**3
NOW = base.NOW
TAB_PT = 760.0 - 143.0
"""The menu's 760 pt less what every tab shows (the full hero 68, the tab bar 35, the dock 40)."""


def _flat(n: int, gb: float) -> tuple[int, ...]:
    """*n* minutes of a slow climb to *gb*: bare byte counts, one a minute, oldest first."""
    return tuple(int((gb - 0.002 * (n - 1 - i)) * GIB) for i in range(n))


DIA = Offer("app:Dia", "Dia", "com.example.canary-dia", 4101, NOW - 86400, int(35.4 * GIB), 82, True, True, "",
            _flat(360, 35.4))
CODEX = Offer("chatgpt_codex", "ChatGPT / Codex", "com.example.canary-codex", 4102, NOW - 7200, int(7.9 * GIB), 93,
              True, False, "it did not reopen after a restart was last asked", _flat(360, 7.9))
AGY = Offer("antigravity", "Antigravity", "com.example.canary-agy", 4103, NOW - 3600, int(3.6 * GIB), 23, False, False,
            "a live session runs inside it", _flat(360, 3.6))
VM = Offer("container_vm", "Container VM", "com.example.canary-vm", 4104, NOW - 600, int(4.5 * GIB), 11, True, True,
           "", _flat(360, 4.5))
OFFERS = (DIA, CODEX, AGY, VM)


def _cap(**over: Any) -> Any:
    """A calm reading whose heavy apps are the four offered ones (no system process unless
    asked: with WindowServer the fourth holder row is a system process)."""
    over.setdefault("other_apps", (ToolGroup(key="app:Dia", label="Dia", kind=capacity.KIND_APP, procs=82,
                                             footprint=int(35.4 * GIB)),))
    over.setdefault("tools", (ToolGroup(key="chatgpt_codex", label="ChatGPT / Codex", procs=93, footprint=int(7.9 * GIB)),
                              ToolGroup(key="container_vm", label="Container VM", kind=capacity.KIND_VM, procs=11,
                                        footprint=int(4.5 * GIB)),
                              ToolGroup(key="antigravity", label="Antigravity", procs=23, footprint=int(3.6 * GIB))))
    over.setdefault("system_big", ())
    return ctab._calm(**over)


WINDOW_SERVER = (SystemProc("WindowServer", int(6.4 * GIB), 0),)
"""This Mac's system holder on 5 December (16): with it, Antigravity is the fifth holder."""


def _with_apps(snap: Any, offers: Any) -> Any:
    """*snap* carrying ``apps`` (``UiSnapshot.apps``, SPEC 16.3). No stand-in: a rename of the
    field, or of ``apps.AppOffer``, fails these tests instead of testing a copy of the old shape."""
    return replace(snap, apps=tuple(offers))


def _snap(offers: Any = OFFERS, cap: Any = None, room: Any = None) -> Any:
    return _with_apps(mw._ui(cap if cap is not None else _cap(),
                             room if room is not None else ctab._room(mw.QUIET_SESSIONS)), offers)


class _Rec:
    def __init__(self) -> None:
        self.quits: list[Any] = []
        self.restarts: list[Any] = []

    def actions(self) -> Any:
        from test_worktrees_tab import _plus

        return _plus(themes.ThemeActions(), app_quit=self.quits.append, app_restart=self.restarts.append)


def _memory(snap: Any, actions: Any = None) -> list[Any]:
    return mw._page(snap, "memory", actions)


def _holders(blocks: list[Any]) -> list[Any]:
    return [b for b in blocks if re.fullmatch(r"mac-mem-holder-\d+", b.key or "")]


def _trends(blocks: list[Any]) -> list[Any]:
    return [b for b in blocks if re.fullmatch(r"mac-mem-trend-\d+", b.key or "")]


def _row(blocks: list[Any], title: str) -> Any:
    hits = [b for b in _holders(blocks) if title in mw._texts([b])]
    assert len(hits) == 1, (title, [mw._texts([b]) for b in _holders(blocks)])
    return hits[0]


def _pills(block: Any) -> list[str]:
    return [t for t in mw._texts([block]) if t in ("Quit…", "Restart…")]


class _LinePen(base._Rec):
    """A real pen that also records every line it is asked to draw, point by point."""

    def __init__(self, sink: list[dict[str, Any]], lines: list[list[tuple[float, float]]]) -> None:
        super().__init__(sink)
        self.lines = lines

    def polyline(self, pts: list[tuple[float, float]], role: Any, width: float) -> None:
        self.lines.append(list(pts))


def _lines(block: Any) -> list[list[tuple[float, float]]]:
    from AppKit import NSImage

    sink: list[dict[str, Any]] = []
    lines: list[list[tuple[float, float]]] = []
    img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, block.height)))
    img.lockFocus()
    try:
        block.paint(_LinePen(sink, lines), card_base.W, block.height)
    finally:
        img.unlockFocus()
    return lines


def _pill_mid(block: Any, label: str) -> float:
    """The middle of the drawn pill *label* on *block*, read from where its text was drawn."""
    hits = [d for d in mw._drawn([block]) if d["text"] == label]
    assert len(hits) == 1, (label, mw._texts([block]))
    return (hits[0]["x0"] + hits[0]["x1"]) / 2.0


# ---------------------------------------------------------------------------
# 1. the pills each offer allows, and none elsewhere
# ---------------------------------------------------------------------------


def test_each_offered_row_draws_only_the_pills_its_offer_allows() -> None:
    """Dia and the container VM may quit and restart; ChatGPT / Codex may only quit; Antigravity
    hosts a session and gets neither. Each row draws exactly that, quiet (accent text on no
    fill), and the overview keeps its one line with no pill."""
    mem = _memory(_snap())
    want = {"Dia": ["Quit…", "Restart…"], "ChatGPT / Codex": ["Quit…"], "Antigravity": [],
            "Container VM": ["Quit…", "Restart…"]}
    for title, pills in want.items():
        block = _row(mem, title)
        assert _pills(block) == pills, (title, mw._texts([block]))
        roles = {d["role"] for d in mw._drawn([block]) if d["text"] in pills}
        assert roles <= {"belkins_cmm_aqua"}, (title, roles)
        if pills:
            assert block.keep_open is False and block.on_click_x is not None, title
        else:
            assert block.action is None and block.on_click_x is None, title
    over = mw._page(_snap(), "overview")
    texts = mw._texts(over)
    assert not [t for t in texts if t in ("Quit…", "Restart…")], texts
    assert mw._texts([mw._key(over, "mac-gain-holder")]) == ["Holding most: Dia 35.4 GB"], \
        mw._texts([mw._key(over, "mac-gain-holder")])


def test_an_app_not_offered_says_why_in_the_offers_words() -> None:
    """No pill and a tooltip with the engine's note; an app with only Quit says why Restart is
    missing. An app with every move offered adds no "not offered" line."""
    mem = _memory(_snap())
    agy = _row(mem, "Antigravity")
    assert "Quit and Restart not offered: a live session runs inside it" in agy.tooltip, agy.tooltip
    codex = _row(mem, "ChatGPT / Codex")
    assert "Restart not offered: it did not reopen after a restart was last asked" in codex.tooltip, codex.tooltip
    assert "not offered" not in _row(mem, "Dia").tooltip, _row(mem, "Dia").tooltip
    # An offer with no note still says that something is not offered, never nothing.
    quiet = replace(AGY, note="")
    assert "Quit and Restart not offered: not read" in _row(_memory(_snap((DIA, CODEX, quiet, VM))),
                                                            "Antigravity").tooltip


def test_every_holder_figure_stays_in_one_column_and_a_row_without_buttons_says_why() -> None:
    """Seen on the live page (5 Dec 2026): ChatGPT, not offered while its Codex worked, drew its
    figure at the right edge while the rows with buttons drew theirs left of the pills. The
    figures now share one right edge, and the place of the buttons carries a few words of why."""
    from cc_usage_widget import apps as A

    hosts = replace(AGY, note=A.NOTE_HOSTS)
    mem = _memory(_snap((DIA, CODEX, hosts, VM)))
    figures = {}
    for title, size in (("Dia", "35.4 GB"), ("ChatGPT / Codex", "7.9 GB"), ("Antigravity", "3.6 GB"),
                        ("Container VM", "4.5 GB")):
        drawn = [d for d in base._paint([_row(mem, title)]) if d["text"] == size]
        assert len(drawn) == 1, (title, base._paint([_row(mem, title)]))
        figures[title] = round(drawn[0]["x1"], 1)
    assert len(set(figures.values())) == 1, figures
    agy = mw._texts([_row(mem, "Antigravity")])
    assert "session inside" in agy and not _pills(_row(mem, "Antigravity")), agy
    assert "session inside" not in mw._texts([_row(mem, "Dia")])
    # A note with no short form still says something, never nothing.
    odd = _memory(_snap((DIA, CODEX, replace(AGY, note="something new"), VM)))
    assert "not offered" in mw._texts([_row(odd, "Antigravity")])


def test_a_page_where_no_row_has_a_button_still_says_why_on_every_row() -> None:
    """SPEC 16.5 Drawn: a row with neither button draws a few words of why. The case the first
    build missed (review w4, CONSIDER 2) is the page where NO row has a button: the sessions
    were not read, or every big app hosts a session or is a terminal. The column for the words
    was sized by the pills alone, so it was 0 wide and no row said why. Every row now draws its
    words, the figures still share one right edge, and no figure runs into the words."""
    from cc_usage_widget import apps as A

    def none(offer: Any, note: str) -> Any:
        return replace(offer, can_quit=False, can_restart=False, note=note)

    offers = (none(DIA, A.NOTE_SESSIONS_UNREAD), none(CODEX, A.NOTE_HOSTS), none(AGY, A.NOTE_TERMINAL),
              none(VM, A.NOTE_HOSTS))
    mem = _memory(_snap(offers))
    want = {"Dia": ("35.4 GB", "sessions not read"), "ChatGPT / Codex": ("7.9 GB", "session inside"),
            "Antigravity": ("3.6 GB", "a terminal"), "Container VM": ("4.5 GB", "session inside")}
    edges = set()
    for title, (size, words) in want.items():
        row = _row(mem, title)
        drawn = base._paint([row])
        assert not _pills(row) and row.on_click_x is None, (title, mw._texts([row]))
        said = [d for d in drawn if d["text"] == words]
        assert len(said) == 1, (title, "no words of why on a page with no button", [d["text"] for d in drawn])
        figure = [d for d in drawn if d["text"] == size]
        assert len(figure) == 1, (title, [d["text"] for d in drawn])
        assert figure[0]["x1"] + 4.0 <= said[0]["x0"], (title, "the figure runs into the words", figure, said)
        edges.add(round(figure[0]["x1"], 1))
    assert len(edges) == 1, ("the figures left one column", edges)


def test_the_pill_clicks_follow_the_labels_whatever_they_say() -> None:
    """The click map and the tooltip words are keyed on ``themes.APP_QUIT_LABEL`` and
    ``APP_RESTART_LABEL``, the labels :func:`themes.holder_app_pills` returns (review w4,
    CONSIDER 7). Keyed on the literals ``Quit…`` and ``Restart…``, rewording either label
    would raise while the Memory page is built, and the page would not open at all. Here the
    labels are reworded for the test, and every drawn pill still sends its own offer."""
    rec = _Rec()

    def keys_are_the_pills() -> None:
        snap = _snap()
        for h in themes.memory_holders(snap.capacity, 4):
            offer = themes.app_offer_for(h, OFFERS)
            pills = themes.holder_app_pills(h, offer)
            try:
                hits, _says = B._holder_moves(offer, pills, rec.actions())
            except KeyError as exc:
                raise AssertionError(f"a pill label has no click: {exc!r}") from None
            assert list(hits) == list(pills), (h.title, list(hits), pills)

    keys_are_the_pills()
    saved = (themes.APP_QUIT_LABEL, themes.APP_RESTART_LABEL)
    try:
        themes.APP_QUIT_LABEL, themes.APP_RESTART_LABEL = "Close app…", "Relaunch…"
        keys_are_the_pills()
        try:
            mem = _memory(_snap(), rec.actions())
        except KeyError as exc:
            raise AssertionError(f"the Memory page did not build with reworded labels: {exc!r}") from None
        dia = _row(mem, "Dia")
        assert [t for t in mw._texts([dia]) if t in ("Close app…", "Relaunch…")] == ["Close app…", "Relaunch…"]
        assert "Close app… asks first" in dia.tooltip and "Relaunch… asks first" in dia.tooltip, dia.tooltip
        dia.on_click_x(_pill_mid(dia, "Close app…"))
        dia.on_click_x(_pill_mid(dia, "Relaunch…"))
        assert rec.quits == [DIA] and rec.restarts == [DIA], (rec.quits, rec.restarts)
    finally:
        themes.APP_QUIT_LABEL, themes.APP_RESTART_LABEL = saved


def test_a_system_process_never_carries_a_pill_whatever_the_offers_say() -> None:
    """WindowServer is a system process: an offer that claims its title, or one with an empty
    key, still draws nothing on its row, and the view functions refuse it at both steps."""
    liar = Offer("", "macOS window server (system)", "com.example.canary-ws", 99, NOW, 6 * GIB, 1, True, True, "",
                 _flat(10, 6.4))
    named = replace(liar, key="system:WindowServer", title="WindowServer")
    mem = _memory(_snap(OFFERS + (liar, named), cap=_cap(system_big=WINDOW_SERVER)))
    ws = _row(mem, "macOS window server (system)")
    assert _pills(ws) == [] and ws.action is None and ws.on_click_x is None, mw._texts([ws])
    assert "no action" in ws.tooltip and "not offered" not in ws.tooltip, ws.tooltip
    assert not [b for b in _trends(mem) if "window server" in (b.tooltip or "")], "a line for a system process"
    # Each guard alone: a system holder that somehow carried a key still matches no offer, and
    # given an offer still draws no pill and no note.
    sys_holder = themes.MemoryHolder("macOS window server (system)", 6 * GIB, True, "tip", "system:WindowServer")
    assert themes.app_offer_for(sys_holder, (named,)) is None
    assert themes.holder_app_pills(sys_holder, DIA) == ()
    assert themes.holder_app_note(sys_holder, AGY) == ""


def test_an_app_with_no_offer_and_a_build_without_offers_draw_wave_three() -> None:
    """A holder the engine made no offer for has no pill, no line and the wave-3 tooltip; a
    snapshot with no ``apps`` at all (a build without the apps engine) draws the same page."""
    browser = ToolGroup(key="app:Browser", label="Browser", kind=capacity.KIND_APP, procs=30, footprint=int(9.0 * GIB))
    cap = _cap(other_apps=(ToolGroup(key="app:Dia", label="Dia", kind=capacity.KIND_APP, procs=82,
                                     footprint=int(35.4 * GIB)), browser))
    mem = _memory(_snap(OFFERS, cap=cap))
    row = _row(mem, "Browser")
    assert _pills(row) == [] and row.action is None and row.on_click_x is None
    assert "not offered" not in row.tooltip and "Quit it to free this" in row.tooltip, row.tooltip
    bare = mw._page(mw._ui(cap, ctab._room(mw.QUIET_SESSIONS)), "memory")
    assert not _trends(bare) and not [t for t in mw._texts(bare) if t in ("Quit…", "Restart…")]
    assert [mw._texts([b]) for b in _holders(bare)][0] == ["35.4 GB", "Dia", "app"], mw._texts(_holders(bare))
    # The window is named once, in the section head, and only when a line is drawn.
    assert mw._texts([mw._key(bare, "mac-mem-holding")]) == ["Holding most", "memory"]
    assert mw._texts([mw._key(mem, "mac-mem-holding")]) == ["Holding most", "memory, last 6 h"]


def test_a_holder_matches_its_offer_by_key_never_by_title() -> None:
    """Two apps can share a title (a cut name, two builds of one browser): an offer whose title is
    Dia's but whose key is another app's never puts pills on Dia's row."""
    impostor = replace(DIA, key="app:Other")
    mem = _memory(_snap((impostor, CODEX, AGY, VM)))
    assert _pills(_row(mem, "Dia")) == []


# ---------------------------------------------------------------------------
# 2. a click sends exactly the offer that drew the row
# ---------------------------------------------------------------------------


def test_a_click_sends_exactly_the_offer_of_the_snapshot_that_drew_the_row() -> None:
    rec = _Rec()
    first = _memory(_snap(), rec.actions())
    dia, vm = _row(first, "Dia"), _row(first, "Container VM")
    # A later snapshot with another Dia (a new pid after a restart) must not change what the
    # rows already drawn send.
    later = replace(DIA, pid=5101, launched_at=NOW)
    _memory(_snap((later, CODEX, AGY, VM)), rec.actions())
    dia.on_click_x(B.X0 + 20.0)
    assert rec.quits == [] and rec.restarts == [], "a click on the name sent something"
    dia.on_click_x(_pill_mid(dia, "Quit…"))
    dia.on_click_x(_pill_mid(dia, "Restart…"))
    vm.on_click_x(_pill_mid(vm, "Restart…"))
    assert rec.quits == [DIA] and rec.quits[0] is DIA, rec.quits
    assert rec.restarts == [DIA, VM] and rec.restarts[0] is DIA and rec.restarts[1] is VM, rec.restarts
    # The keyboard or accessibility press runs the row's first pill: Quit…, which asks first.
    _row(_memory(_snap(), rec.actions()), "ChatGPT / Codex").action()
    assert rec.quits[-1] is CODEX and len(rec.restarts) == 2
    # Nothing about an offer is kept by the theme module.
    held = [k for k, v in vars(B).items() if any(v is o for o in OFFERS + (later,))]
    assert not held, held


def test_the_gap_between_two_pills_sends_nothing() -> None:
    """The slack around each pill stops halfway to the next, so a click between Quit… and
    Restart… sends neither, and a click just past Restart… still lands on it."""
    rec = _Rec()
    dia = _row(_memory(_snap(), rec.actions()), "Dia")
    q = [d for d in mw._drawn([dia]) if d["text"] == "Quit…"][0]
    r = [d for d in mw._drawn([dia]) if d["text"] == "Restart…"][0]
    assert q["x1"] < r["x0"], (q, r)
    spans = B._pill_spans(("Quit…", "Restart…"))
    gap_mid = (spans[0][2] + spans[1][1]) / 2.0
    dia.on_click_x(gap_mid + 0.01)
    assert rec.restarts == [DIA] and rec.quits == [], (rec.quits, rec.restarts)
    dia.on_click_x(gap_mid - 0.01)
    assert rec.quits == [DIA], rec.quits
    dia.on_click_x(spans[0][1] - 10.0)
    assert len(rec.quits) == 1 and len(rec.restarts) == 1, "a click beside the pills sent something"


# ---------------------------------------------------------------------------
# 3. the six-hour line: measured points only
# ---------------------------------------------------------------------------


def test_one_point_is_not_a_line() -> None:
    """No line for an app with no history or a single measured point (however many minutes were
    not read beside it); two measured points draw one."""
    for history in ((), (int(3 * GIB),), (None, int(3 * GIB), None), ((NOW - 60, None), (NOW, int(3 * GIB)))):
        offer = replace(DIA, history=history)
        assert themes.app_trend(offer) is None, history
        mem = _memory(_snap((offer,)))
        assert not _trends(mem), (history, [b.key for b in _trends(mem)])
    two = replace(DIA, history=(int(3 * GIB), int(3.1 * GIB)))
    mem = _memory(_snap((two,)))
    assert [b.key for b in _trends(mem)] == ["mac-mem-trend-0"], [b.key for b in mem]


def test_the_line_draws_every_measured_point_and_nothing_else() -> None:
    """360 minutes draw 360 points, the newest at the right end and the oldest at the left; a
    minute not read splits the line instead of drawing a zero or a guessed slope."""
    trend_block = _trends(_memory(_snap((DIA,))))[0]
    lines = _lines(trend_block)
    assert sum(len(run) for run in lines) == 360 and len(lines) == 1, [len(r) for r in lines]
    xs = [x for x, _ in lines[0]]
    # 360 points one a minute are 359 minutes old at the oldest: one minute short of the left end.
    width = B.X1 - B.X0
    assert xs == sorted(xs) and abs(xs[0] - (B.X0 + width / 360.0)) < 1e-6, (xs[0], xs[-1])
    assert xs[-1] == B.X1, xs[-1]
    gappy = replace(DIA, history=(int(30 * GIB), int(31 * GIB), None, None, int(32 * GIB), int(33 * GIB), -5,
                                  float("nan"), True, int(34 * GIB)))
    trend = themes.app_trend(gappy)
    assert trend is not None and trend.points == 5 and trend.low == int(30 * GIB), trend
    lines = _lines(_trends(_memory(_snap((gappy,))))[0])
    assert [len(run) for run in lines] == [2, 2, 1], [len(run) for run in lines]
    # One minute not read is a gap too: its neighbours are not joined by a guessed slope.
    one_gap = themes.app_trend(replace(DIA, history=(int(30 * GIB), None, int(31 * GIB), int(32 * GIB))))
    assert one_gap is not None and [len(s) for s in one_gap.segments] == [1, 2], one_gap.segments
    stamped = themes.app_trend(replace(DIA, history=((NOW - 180, int(30 * GIB)), (NOW - 120, None),
                                                     (NOW - 60, int(31 * GIB)), (NOW, int(32 * GIB)))))
    assert stamped is not None and [len(s) for s in stamped.segments] == [1, 2], stamped.segments
    missing = themes.app_trend(replace(DIA, history=((NOW - 180, int(30 * GIB)), (NOW - 60, int(31 * GIB)),
                                                     (NOW, int(32 * GIB)))))
    assert missing is not None and [len(s) for s in missing.segments] == [1, 2], missing.segments
    ys = [y for run in lines for _, y in run]
    block_h = _trends(_memory(_snap((gappy,))))[0].height
    assert all(0.0 <= y <= block_h for y in ys), ys


def test_timed_points_keep_their_own_minutes() -> None:
    """``(epoch seconds, bytes)`` pairs are placed by their time, a point older than six hours
    is not drawn, and two points far apart are not joined."""
    hist = ((NOW - 8 * 3600, int(9 * GIB)), (NOW - 120 * 60, int(5 * GIB)), (NOW - 119 * 60, int(5 * GIB)),
            (NOW - 30 * 60, int(6 * GIB)), (NOW, int(7 * GIB)))
    trend = themes.app_trend(replace(DIA, history=hist))
    assert trend is not None and trend.points == 4 and trend.high == int(7 * GIB), trend
    assert [len(s) for s in trend.segments] == [2, 1, 1], trend.segments
    assert trend.segments[0][0][0] == 120.0 and trend.span_min == 120.0
    assert themes.trend_span_words(trend.span_min) == "2 h" and themes.trend_span_words(130) == "2 h 10 min"
    assert themes.trend_span_words(40) == "40 min" and themes.trend_span_words(360) == "6 h"
    tip = themes.app_trend_tip("Dia", trend)
    assert tip.startswith("Dia over the last 2 h (4 points, one a minute): low 5.0 GB, high 7.0 GB"), tip


# ---------------------------------------------------------------------------
# 4. the screen: one filled button, 760 pt, folding lines first, nothing private
# ---------------------------------------------------------------------------


def _states() -> dict[str, Any]:
    out = {}
    for name, snap in mw._states().items():
        out[name] = _with_apps(snap, OFFERS)
    out["offers"] = _snap()
    out["offers-pressure"] = _with_apps(mw._ui(replace(_cap(), state=capacity.STATE_CRITICAL, headroom=0,
                                                       leftovers=ctab.SIX_PROVEN + ctab.THREE_LISTED),
                                               ctab._room(mw.QUIET_SESSIONS, replace(ctab.NO_CRIT, machine="no"))),
                                        OFFERS)
    return out


def test_one_filled_button_per_screen_still_holds_with_offers() -> None:
    for name, snap in _states().items():
        for page in B.MAC_PAGES:
            filled = [d["text"] for d in mw._drawn(mw._page(snap, page)) if d["role"] == "mac_on_aqua"]
            assert len(filled) <= 1, (name, page, filled)
            assert not [t for t in filled if t in ("Quit…", "Restart…")], (name, page, filled)


def test_the_memory_page_fits_760_pt_folding_the_lines_first() -> None:
    """Every state fits; where the page had to fold, the lines went before any holder, and a
    holder row and a line keep their own heights (nothing is shrunk)."""
    for name, snap in _states().items():
        mem = _memory(snap)
        h = sum(b.height for b in mem)
        assert h <= TAB_PT, (name, h)
        holders, trends = _holders(mem), _trends(mem)
        assert all(b.height == 25.0 for b in holders), (name, [b.height for b in holders])
        assert all(b.height == 18.0 for b in trends), (name, [b.height for b in trends])
        if len(holders) < 4 and snap.capacity is not None and len(themes.memory_holders(snap.capacity, 4)) == 4:
            assert not trends, (name, "a holder folded while a line was still drawn")


def test_a_tall_page_drops_lines_from_the_bottom_before_any_holder() -> None:
    """On this Mac's figures the page fits with every line (557 pt of 617), so the fold is driven
    by a smaller budget: 18 pt short drops the bottom line only; 72 pt short drops all four lines
    and keeps all four holders; one more point drops the bottom holder. Rows keep 25 pt and lines
    18 pt throughout: the page folds, it never shrinks."""
    snap = _snap()
    full = sum(b.height for b in _memory(snap))
    assert len(_trends(_memory(snap))) == 4 and full <= TAB_PT, full
    want = {full: (4, 4), full - 1.0: (4, 3), full - 18.0: (4, 3), full - 19.0: (4, 2), full - 72.0: (4, 0),
            full - 73.0: (3, 0)}
    saved, card_fn = B.MAC_TAB_PT, B._mac_memory_card
    builds: list[int] = []

    def counted(*a: Any, **k: Any) -> Any:
        builds.append(1)
        return card_fn(*a, **k)

    try:
        # The lines fold by arithmetic: one build to measure, one to fit, one per holder folded.
        B._mac_memory_card = counted
        for budget, most in ((full - 72.0, 2), (full - 73.0, 3)):
            B.MAC_TAB_PT = budget
            builds.clear()
            _memory(snap)
            assert len(builds) <= most, (full - budget, len(builds))
        B._mac_memory_card = card_fn
        for budget, (n_holders, n_lines) in want.items():
            B.MAC_TAB_PT = budget
            mem = _memory(snap)
            holders, trends = _holders(mem), _trends(mem)
            assert (len(holders), len(trends)) == (n_holders, n_lines), (full - budget, len(holders), len(trends))
            assert [b.key for b in trends] == [f"mac-mem-trend-{i}" for i in range(n_lines)], [b.key for b in trends]
            assert sum(b.height for b in mem) <= budget, (budget, sum(b.height for b in mem))
            assert all(b.height == 25.0 for b in holders) and all(b.height == 18.0 for b in trends)
    finally:
        B.MAC_TAB_PT, B._mac_memory_card = saved, card_fn


def test_no_identity_or_path_reaches_a_drawn_string_or_tooltip() -> None:
    """The bundle id, pid and launch time travel in the offer to the action only: none is drawn,
    put in a tooltip or read aloud."""
    for page in ("memory", "overview"):
        blocks = mw._page(_snap(), page)
        said = " ".join(mw._texts(blocks) + [b.tooltip or "" for b in blocks] + [getattr(b, "ax", "") or ""
                                                                                    for b in blocks])
        for canary in ("com.example", "canary", "4101", "4104"):
            assert canary not in said, (page, canary)
        assert not re.search(r"/(Users|Applications|private)/", said), page


def test_a_figure_that_leaves_a_vm_out_says_so_in_the_rows_tooltip() -> None:
    """SPEC-CAPACITY 17.7: when the container app's figure leaves out a VM the panel could not
    tie to it, the row's tooltip says so, so the number beside Quit is never read as the whole;
    a row whose figure is whole adds nothing."""
    note = "Its VM is not counted: the panel could not tell which app runs it."
    told = replace(VM, figure_note=note)
    mem = _memory(_snap((DIA, CODEX, AGY, told)))
    assert note in _row(mem, "Container VM").tooltip.split("\n"), _row(mem, "Container VM").tooltip
    assert note not in _row(mem, "Dia").tooltip
    assert note not in _row(_memory(_snap()), "Container VM").tooltip


def test_nothing_promises_more_than_the_quit_reaches() -> None:
    """The container row is the whole Capacity group (Docker's VM and another runtime: 9.6 GB),
    but Quit reaches only what Docker's offer measured (4.6 GB), the figure its confirmation
    sheet shows. The row keeps the group's figure, and every promise beside it names the
    offer's: the row's tooltip and its accessibility words say ``Quit frees about 4.6 GB of
    it``, the Quit pill's own words say about 4.6 GB, and nothing says it frees 9.6 GB. A row
    whose offer measured the whole figure (Dia) keeps its promise of the whole (the control),
    and so does the Overview's holding-most line, which names the same promise."""
    docker = replace(VM, title="Docker Desktop", footprint=int(4.6 * GIB))
    group = ToolGroup(key="container_vm", label="Container VM", kind=capacity.KIND_VM, procs=19,
                      footprint=int(9.6 * GIB))
    cap = _cap(other_apps=(), tools=(group,))
    mem = _memory(_snap((docker,), cap=cap))
    row = _row(mem, "Container VM")
    assert "9.6 GB" in mw._texts([row]), mw._texts([row])
    assert "about 9.6 GB" not in row.tooltip and "about 9.6 GB" not in row.ax, (row.tooltip, row.ax)
    assert "Container VM: 9.6 GB. Quit frees about 4.6 GB of it." in row.tooltip.split("\n"), row.tooltip
    assert "Quit frees about 4.6 GB of it" in row.ax, row.ax
    assert ("Quit… asks first, then asks the app to quit, which frees about 4.6 GB; it may ask to save."
            in row.tooltip), row.tooltip
    whole = _row(_memory(_snap()), "Dia")
    assert "Dia: 35.4 GB. Quit it to free this: about 35.4 GB." in whole.tooltip.split("\n"), whole.tooltip
    assert "Quit frees" not in whole.ax and "which frees" not in whole.tooltip, (whole.ax, whole.tooltip)
    # The Overview names the same holder with the same promise, under the gain or alone.
    overview = mw._page(_snap((docker,), cap=cap), "overview")
    line = mw._key(overview, "mac-gain-holder")
    assert line.tooltip == "Container VM: 9.6 GB. Quit frees about 4.6 GB of it.", line.tooltip
    calm = mw._page(_snap((docker,), cap=cap, room=ctab._room(())), "overview")
    alone = mw._key(calm, "mac-gain-none")
    assert alone.tooltip == "Container VM: 9.6 GB. Quit frees about 4.6 GB of it.", alone.tooltip


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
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
            with base._belkins_sandbox():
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
