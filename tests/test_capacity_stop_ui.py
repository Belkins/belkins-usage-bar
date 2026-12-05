"""Capacity's Stop slice in the menu (SPEC-CAPACITY 12.4, 12.5): leftovers, and Stop.

The menu lists developer processes nobody is waiting for any more and lets a person stop one
after a sheet. What these tests hold, and why each matters:

* every layout lists the leftovers when there are some and draws nothing new when there are
  none: an empty "Leftovers" heading reads as "the panel looked and found something";
* a listed (detached, small, origin unproven) leftover changes no alert surface: it is not
  evidence that anything needs a person, and a strip that turned orange for it would teach
  people to ignore the strip;
* a leftover that asks for attention raises the tone and takes the strip's alarm, unless the
  critical state or a runaway that is not a leftover outranks it;
* the pill says what a click does (Stop, Stop 3, stopping…, Force stop), a click on it asks
  first and a click elsewhere on the strip opens the Mac tab (SPEC-CAPACITY 13.5);
* "no" sends nothing; "yes" sends exactly the identities the sheet named, (pid, start_us)
  pairs, never a pid alone (trap 2.2); "Stop all" sends only the proven ones; Force stop is
  offered only for one still running after a Stop;
* the sheets say what it is, why the panel thinks nobody waits for it and what the button
  does, from the label, the size and the evidence alone: no other field of the Leftover leaks;
* a very long label cannot widen the menu; the card block stays inside 130 pt; the Hub
  inside 760 pt; the default title is unchanged.

Nothing here signals anything: the worker's ``submit`` is a recorder, the confirmation is
injected, and every pid is a literal in a fixture.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_capacity_stop_ui.py
"""

from __future__ import annotations

import builtins
import os
import re
import subprocess
import sys
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import capacity  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import procs  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.capacity import Leftover, Runaway  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

import test_capacity_ui as base  # noqa: E402

GIB = 1024**3
MIB = 1024**2
NOW = base.NOW
CANARY = "ZQ9-canary"

# ---------------------------------------------------------------------------
# fixtures: literals, synthetic names, invented pids (never signalled: submit is a recorder)
# ---------------------------------------------------------------------------

PROVEN = Leftover(pid=700, start_us=1_796_000_000_000_011, label="node vitest", klass="proven",
                  evidence="left by orbit-7c, which ended 14:02", footprint=1300 * MIB, procs=3,
                  age_seconds=4000.0, session="orbit-7c")
PROVEN2 = Leftover(pid=701, start_us=1_796_000_000_000_012, label="node vite", klass="proven",
                   evidence="its session ended 14:02", footprint=200 * MIB)
PROVEN3 = Leftover(pid=703, start_us=1_796_000_000_000_014, label="tsx watch", klass="proven",
                   evidence="its session ended 14:05", footprint=90 * MIB)
LIKELY = Leftover(pid=704, start_us=1_796_000_000_000_015, label="node next", klass="likely",
                  evidence="folder deleted", footprint=600 * MIB, procs=2)
BIG = Leftover(pid=705, start_us=1_796_000_000_000_016, label="java gradle", klass="big",
               evidence="origin unknown", footprint=3 * GIB, procs=4)
LISTED = Leftover(pid=702, start_us=1_796_000_000_000_013, label="python3 serve.py", klass="listed",
                  evidence="detached, 72 h", footprint=50 * MIB)

STOPPING = replace(PROVEN, stop_state="stopping")
STILL = replace(PROVEN, stop_state="still_running")


def _cap(*lefts: Leftover, **over: Any) -> capacity.CapacitySnapshot:
    """The phase-0 fixture with NO runaway (unless given) and these leftovers."""
    over.setdefault("runaways", ())
    return base._cap(leftovers=tuple(lefts), **over)


def _snap(cap: capacity.CapacitySnapshot | None, **settings: Any) -> Any:
    return base._snapshot(cap, **settings)


class _Calls:
    """What the theme's actions were asked to do."""

    def __init__(self) -> None:
        self.stops: list[tuple[Any, ...]] = []
        self.forces: list[Any] = []
        self.opened = 0

    def actions(self) -> themes.ThemeActions:
        return themes.ThemeActions(
            capacity_stop=lambda lefts: self.stops.append(tuple(lefts)),
            capacity_force_stop=lambda left: self.forces.append(left),
            open_activity_monitor=self._open,
        )

    def _open(self) -> None:
        self.opened += 1


@contextmanager
def _app(answer: bool) -> Iterator[tuple[Any, list[tuple[Any, Any]], list[tuple[str, str, str]]]]:
    """An app whose confirmation answers *answer*, whose worker only records, and whose
    after-menu deferral runs at once. Yields (app, submitted, asked)."""
    asked: list[tuple[str, str, str]] = []
    submitted: list[tuple[Any, Any]] = []

    def confirm(title: str, message: str, ok: str = "OK") -> bool:
        asked.append((title, message, ok))
        return answer

    app = app_mod.CCUsageWidgetApp(confirm=confirm)
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    app._after_menu = lambda fn: fn()  # type: ignore[method-assign]
    try:
        yield app, submitted, asked
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


def _items_by_prefix(items: Any, prefix: str) -> list[Any]:
    out: list[Any] = []
    for item in items:
        if item is None or not hasattr(item, "title"):
            continue
        if str(item.title).strip().startswith(prefix):
            out.append(item)
        try:
            out += _items_by_prefix(list(item.values()), prefix)
        except Exception:
            pass
    return out


def _strip_text(snap: Any) -> tuple[list[str], Any]:
    with base._belkins_sandbox():
        belkins_theme.build(snap, NOW, themes.ThemeActions())  # registers the theme's colour roles
        block = base._strip(snap)
        return [d["text"] for d in base._paint([block])], block


def _pill_x(block: Any, word: str) -> float:
    """The middle of the drawn pill that says *word*, measured from the paint itself."""
    with base._belkins_sandbox():
        drawn = base._paint([block])
    hits = [d for d in drawn if d["text"] == word]
    assert hits, (word, [d["text"] for d in drawn])
    widest = max(hits, key=lambda d: d["x1"] - d["x0"])
    return (widest["x0"] + widest["x1"]) / 2.0


def _strip_with(snap: Any, calls: _Calls) -> Any:
    with base._belkins_sandbox():
        belkins_theme.build(snap, NOW, themes.ThemeActions())
        return belkins_theme._hub_capacity_strip_block(snap, calls.actions())


# ---------------------------------------------------------------------------
# lists: every layout, and nothing new without leftovers
# ---------------------------------------------------------------------------


def test_every_layout_lists_every_leftover_and_nothing_new_without_them() -> None:
    """Glance, Classic and the card layouts' tail submenu list every leftover, the listed one
    too, with its label, size, class word and evidence; the Belkins tooltip lists them all.
    With no leftovers no layout draws a Leftovers heading or a Stop row."""
    snap = _snap(_cap(PROVEN, PROVEN2, LISTED))
    want = ("Leftovers", "Stop node vitest  1.3 GB", "left by orbit-7c, which ended 14:02",
            "Stop node vite  200 MB", "its session ended 14:02", "Stop python3 serve.py  50 MB",
            "detached, 72 h", "Stop all left behind (2)")
    with _app(False) as (app, _sub, _asked):
        for theme in ("glance", "classic", "tail"):
            text = "\n".join(base._layout_text(app, theme, replace(snap, settings={**snap.settings,
                                                                                   "menu_theme": theme})))
            missing = [w for w in want if w not in text]
            assert not missing, (theme, missing, text)
        _drawn, block = _strip_text(snap)
        for line in ("node vitest: left behind · 1.3 GB, left by orbit-7c, which ended 14:02",
                     "python3 serve.py: 50 MB, detached, 72 h", "bswap capacity stop"):
            assert line in block.tooltip, (line, block.tooltip)
        empty = _snap(_cap())
        for theme in ("glance", "classic", "tail"):
            text = "\n".join(base._layout_text(app, theme, replace(empty, settings={**empty.settings,
                                                                                    "menu_theme": theme})))
            assert "Leftovers" not in text and "Stop" not in text, (theme, text)
        _drawn, block = _strip_text(empty)
        assert "Leftovers" not in block.tooltip and "bswap capacity stop" not in block.tooltip, block.tooltip
        assert not any("Stop" in t for t in _drawn), _drawn


def test_a_listed_leftover_changes_no_alert_surface() -> None:
    """A listed leftover is in the full list and nowhere else (SPEC 12.2): the tone, the
    words, the card block, the strip's line and pill are what they are with no leftover."""
    calm = themes.capacity_view(_cap())
    listed = themes.capacity_view(_cap(LISTED))
    for field in ("tone", "severity", "head", "detail", "alert_word", "alert_line", "leftover_pill",
                  "leftover_targets", "card_more"):
        assert getattr(listed, field) == getattr(calm, field), (field, getattr(listed, field), getattr(calm, field))
    assert listed.card_rows() == () == calm.card_rows()
    for theme in ("apple", "dense", "cards"):
        assert base._cap_blocks(theme, _snap(_cap(LISTED), menu_theme=theme)) == [], theme
    tail = [r for r in themes.tail_rows(_snap(_cap(LISTED), menu_theme="apple")) if r and r["id"] == "capacity"]
    assert tail[0]["detail"] == "+4 · calm", tail
    drawn, block = _strip_text(_snap(_cap(LISTED)))
    quiet, _ = _strip_text(_snap(_cap()))
    assert drawn == quiet, (drawn, quiet)
    assert block.on_click_x is None, "a listed leftover put an action on the strip"


def test_an_attention_leftover_raises_the_alert_surfaces() -> None:
    """Each class that asks for attention raises the tone to warn on a calm Mac, names itself
    in the header word and the strip's line, and brings the card block."""
    for left, word in ((PROVEN, "left behind"), (LIKELY, "likely left behind"), (BIG, "big")):
        view = themes.capacity_view(_cap(left))
        assert view.severity == "ok" and view.tone == "warn", (left.klass, view.tone)
        assert view.head == f"+4 · {word}", view.head
        assert view.alert_word == word and view.alert_line == f"{left.label} · {word}", view.alert_line
        assert [r.leftover for r in view.card_rows() if r.group == "leftovers"] == [left], view.card_rows()
        assert view.card_heading == "Left behind", view.card_heading
        drawn, _block = _strip_text(_snap(_cap(left)))
        assert any(t.startswith(f"Mac · 4 slots · {left.label} · {word}") for t in drawn), drawn
        assert "calm" not in drawn, drawn
    two = themes.capacity_view(_cap(PROVEN, LIKELY))
    assert two.alert_line == "node vitest · left behind · +1 more", two.alert_line


# ---------------------------------------------------------------------------
# the strip's pill
# ---------------------------------------------------------------------------


def test_the_pill_says_what_a_click_does() -> None:
    """Stop for one; Stop 3 when three proven wait (the action is then all of them); Stop for
    a big one; stopping… with nothing to click; Force stop once it is still running."""
    cases = (
        ((PROVEN,), "Stop", (PROVEN,), False),
        ((PROVEN, PROVEN2, PROVEN3, LIKELY), "Stop 3", (PROVEN, PROVEN2, PROVEN3), False),
        ((BIG,), "Stop", (BIG,), False),
        ((STOPPING, PROVEN2), "stopping…", (), False),
        ((STILL, PROVEN2), "Force stop", (STILL,), True),
    )
    for lefts, pill, targets, force in cases:
        view = themes.capacity_view(_cap(*lefts))
        assert (view.leftover_pill, view.leftover_targets, view.leftover_force) == (pill, targets, force), (
            pill, view.leftover_pill, [t.pid for t in view.leftover_targets])
        calls = _Calls()
        block = _strip_with(_snap(_cap(*lefts)), calls)
        drawn, _ = _strip_text(_snap(_cap(*lefts)))
        assert pill in drawn, (pill, drawn)
        assert f"{pill} button" in block.ax, block.ax
        if targets:
            block.on_click_x(_pill_x(block, pill))
            assert (calls.stops, calls.forces) == (([], [STILL]) if force else ([targets], [])), (calls.stops, calls.forces)
            assert calls.opened == 0 and block.keep_open is False, "the menu must close for the sheet"
        else:
            assert block.on_click_x is None, "stopping… offered a click"
            assert block.action is not None and block.action != calls.actions().capacity_stop
            with base._belkins_sandbox():
                block.action()
                assert belkins_theme.get_active_tab() == "mac" and block.keep_open is True
            assert (calls.stops, calls.forces, calls.opened) == ([], [], 0), "stopping… sent a stop"


def test_a_click_beside_the_pill_opens_the_mac_tab_and_stops_nothing() -> None:
    """Only the pill stops. The rest of the strip opens the Mac tab and keeps the menu open
    (SPEC-CAPACITY 13.5); Activity Monitor moved to that tab's machine line."""
    calls = _Calls()
    block = _strip_with(_snap(_cap(PROVEN)), calls)
    pill_mid = _pill_x(block, "Stop")
    with base._belkins_sandbox():
        for x in (40.0, 150.0, 260.0):
            assert x < pill_mid - 30
            belkins_theme.set_active_tab("party")
            block.on_click_x(x)
            assert belkins_theme.get_active_tab() == "mac" and block.keep_open is True, x
    assert (calls.stops, calls.forces, calls.opened) == ([], [], 0), (calls.stops, calls.opened)
    block.on_click_x(pill_mid)
    assert calls.stops == [(PROVEN,)] and calls.opened == 0 and block.keep_open is False, calls.stops


def test_what_outranks_a_leftover_on_the_strip() -> None:
    """The critical state keeps its word and offers nothing to stop; a runaway that is not a
    leftover keeps the alarm; a runaway that IS the leftover offers the stop; a soft state
    does not outrank a leftover; the panel over its cap does not either."""
    crit = themes.capacity_view(_cap(PROVEN, state=capacity.STATE_CRITICAL, states=(capacity.STATE_CRITICAL,),
                                     headroom=0, machine=base._machine(pressure="critical")))
    assert crit.leftover_pill == "" and crit.leftover_targets == (), crit.leftover_pill
    drawn, block = _strip_text(_snap(_cap(PROVEN, state=capacity.STATE_CRITICAL, states=(capacity.STATE_CRITICAL,),
                                          headroom=0, machine=base._machine(pressure="critical"))))
    assert "memory critical" in drawn and "Stop" not in drawn and block.on_click_x is None, drawn

    other = Runaway(pid=102, start_us=2, label="node webpack", owner="orbit-7c", rule="fast", footprint=4 * GIB)
    run = themes.capacity_view(_cap(PROVEN, runaways=(other,)))
    assert run.alert_word == "runaway" and run.leftover_pill == "", (run.alert_word, run.leftover_pill)
    same = Runaway(pid=PROVEN.pid, start_us=PROVEN.start_us, label="node vitest", owner="detached",
                   rule="stuck", footprint=3 * GIB)
    own = themes.capacity_view(_cap(PROVEN, runaways=(same,)))
    assert own.leftover_pill == "Stop" and own.leftover_targets == (PROVEN,), own.leftover_pill
    assert [r.group for r in own.card_rows()].count("runaways") == 0, "the same process drawn twice"
    soft = themes.capacity_view(_cap(PROVEN, state=capacity.STATE_SWAPPING, states=(capacity.STATE_SWAPPING,)))
    assert soft.leftover_pill == "Stop" and soft.tone == "warn", (soft.leftover_pill, soft.tone)
    over = themes.capacity_view(_cap(PROVEN, self_over_cap=True))
    assert over.leftover_pill == "Stop" and over.alert_word == "left behind", over.alert_word


# ---------------------------------------------------------------------------
# asking, and what is sent
# ---------------------------------------------------------------------------


def test_the_strip_pill_asks_then_submits_exactly_the_identity() -> None:
    """From the default layout's pill through the app's theme action: the sheet first, then
    exactly ("capacity_stop", ((pid, start_us),)); a "no" sends nothing and logs one line."""
    snap = _snap(_cap(PROVEN))
    logged: list[str] = []
    orig_log = app_mod._log
    app_mod._log = lambda message: logged.append(message)
    try:
        for answer in (False, True):
            with _app(answer) as (app, submitted, asked):
                with base._belkins_sandbox():
                    belkins_theme.build(snap, NOW, themes.ThemeActions())
                    block = belkins_theme._hub_capacity_strip_block(snap, app._theme_actions(snap))
                block.on_click_x(_pill_x(block, "Stop"))
                assert len(asked) == 1 and asked[0][0] == "Stop node vitest?" and asked[0][2] == "Stop", asked
                if answer:
                    assert submitted == [("capacity_stop", ((700, 1_796_000_000_000_011),))], submitted
                else:
                    assert submitted == [], submitted
                    assert [m for m in logged if "declined" in m] == ["capacity stop declined: node vitest"], logged
    finally:
        app_mod._log = orig_log


def test_yes_sends_exactly_the_identities_the_sheet_named() -> None:
    """One, all proven, and force stop, asserted as literals. Stop all never carries a likely,
    big or listed one; a leftover a Stop is under way for is not sent again; Force stop is
    only for one still running after a Stop, and a Stop is not sent to it again."""
    with _app(True) as (app, submitted, asked):
        assert app._on_capacity_stop((PROVEN,)) is True
        assert app._on_capacity_stop((PROVEN, PROVEN2, LIKELY, BIG, LISTED)) is True
        assert app._on_capacity_force_stop(STILL) is True
        assert submitted == [
            ("capacity_stop", ((700, 1_796_000_000_000_011),)),
            ("capacity_stop", ((700, 1_796_000_000_000_011), (701, 1_796_000_000_000_012))),
            ("capacity_force_stop", (700, 1_796_000_000_000_011)),
        ], submitted
        assert [a[2] for a in asked] == ["Stop", "Stop 2", "Force stop"], asked
        del submitted[:], asked[:]
        for refused in (lambda: app._on_capacity_stop((STOPPING,)), lambda: app._on_capacity_stop((STILL,)),
                        lambda: app._on_capacity_force_stop(PROVEN), lambda: app._on_capacity_force_stop(STOPPING),
                        lambda: app._on_capacity_stop(()), lambda: app._on_capacity_stop((LIKELY, LISTED))):
            assert refused() is False
        assert (submitted, asked) == ([], []), (submitted, asked)
        # A row-by-row stop of a likely, big or listed one is allowed: each has its own sheet.
        for left in (LIKELY, BIG, LISTED):
            assert app._on_capacity_stop((left,)) is True
        assert [p for _n, p in submitted] == [((704, 1_796_000_000_000_015),), ((705, 1_796_000_000_000_016),),
                                              ((702, 1_796_000_000_000_013),)], submitted
    with _app(False) as (app, submitted, asked):
        assert app._on_capacity_stop((PROVEN, PROVEN2)) is False
        assert app._on_capacity_force_stop(STILL) is False
        assert submitted == [] and len(asked) == 2, (submitted, asked)


def test_native_rows_ask_then_stop_and_say_stopping() -> None:
    """The Leftovers rows of the tail's Mac submenu (and Glance, Classic): Stop asks and sends;
    Stop all sends every proven one; a stopping row has nothing to click; a still running one
    offers Force stop."""
    snap = _snap(_cap(PROVEN2, PROVEN3, LISTED, STILL, STOPPING), menu_theme="apple")
    with _app(True) as (app, submitted, asked):
        for detail in (True, False):
            del submitted[:], asked[:]
            items = app._capacity_items(snap, detail=detail)
            one = _items_by_prefix(items, "Stop node vite ")
            assert len(one) == 1 and one[0].callback is not None, [i.title for i in one]
            one[0].callback(one[0])
            every = _items_by_prefix(items, "Stop all left behind (2)")
            assert len(every) == 1, _items_by_prefix(items, "Stop all")
            every[0].callback(every[0])
            force = _items_by_prefix(items, "Force stop node vitest")
            assert len(force) == 1 and str(force[0].title).endswith("  1.3 GB"), force
            assert any(t.strip().startswith("left by orbit-7c, which ended 14:02")
                       for t in base._titles(items)), base._titles(items)
            titles = [t.strip() for t in base._titles(items)]
            assert "its session ended 14:05" in titles, titles
            # The second line is the evidence alone: with the class word after it the line passed
            # the menu's width and ended in "· l…". No title may end in a cut class word.
            assert not any("· left behind" in t or t.endswith("· l…") for t in titles), titles
            # Under a Force stop row the state comes first, so a cut takes the evidence's end.
            after_force = titles[titles.index(str(force[0].title).strip()) + 1]
            assert after_force.startswith("still running · left by orbit-7c"), after_force
            force[0].callback(force[0])
            busy = [i for i in _items_by_prefix(items, "node vitest") if "stopping…" in str(i.title)]
            assert len(busy) == 1 and busy[0].callback is None, [str(i.title) for i in busy]
            assert submitted == [
                ("capacity_stop", ((701, 1_796_000_000_000_012),)),
                ("capacity_stop", ((701, 1_796_000_000_000_012), (703, 1_796_000_000_000_014))),
                ("capacity_force_stop", (700, 1_796_000_000_000_011)),
            ], (detail, submitted)
    # One proven waiting: no Stop all row.
    with _app(True) as (app, _sub, _asked):
        assert not _items_by_prefix(app._capacity_items(_snap(_cap(PROVEN, LIKELY)), detail=True), "Stop all")


def test_card_layout_alarm_rows_ask_then_stop() -> None:
    """In Apple, Dense and Cards the alarm row of a leftover is the button: it asks for the
    leftover it names; a runaway's row and a stopping row have nothing to click."""
    other = Runaway(pid=102, start_us=2, label="node webpack", owner="orbit-7c", rule="fast", footprint=4 * GIB)
    for theme in ("apple", "dense", "cards"):
        calls = _Calls()
        blocks = themes.build_blocks(theme, _snap(_cap(STILL, PROVEN2, runaways=(other,)), menu_theme=theme),
                                     NOW, calls.actions())
        caps = [b for b in blocks if "capacity" in (b.key or "")]
        clickable = [b for b in caps if b.action is not None]
        assert len(clickable) == 1, (theme, [(b.key, b.ax) for b in caps])
        clickable[0].action()
        assert (calls.stops, calls.forces) == ([], [STILL]), (theme, calls.stops, calls.forces)
        assert "Asks before it stops anything" in clickable[0].ax, clickable[0].ax
        calls = _Calls()
        blocks = themes.build_blocks(theme, _snap(_cap(PROVEN), menu_theme=theme), NOW, calls.actions())
        [b for b in blocks if b.action is not None and "capacity" in (b.key or "")][0].action()
        assert calls.stops == [(PROVEN,)], (theme, calls.stops)
        calls = _Calls()
        blocks = themes.build_blocks(theme, _snap(_cap(STOPPING), menu_theme=theme), NOW, calls.actions())
        assert not [b for b in blocks if b.action is not None and "capacity" in (b.key or "")], theme

    # A card row is one line with no button on it, so its right-hand text ends in what a
    # click does. "left behind · 1.3 GB" under a heading that already says "Left behind" read
    # as a fact: nothing showed that the row can be pressed.
    view = themes.capacity_view(_cap(PROVEN, STILL, STOPPING))
    said = {row.left: row.right for row in view.card_rows() if row.leftover is not None}
    assert said["node vitest"] in ("1.3 GB · Stop", "still running · Force stop", "stopping…"), said
    one = {row.left: (row.right, row.tip) for row in themes.capacity_view(_cap(PROVEN)).card_rows() if row.leftover is not None}
    assert one["node vitest"][0] == "1.3 GB · Stop" and "you are asked first" in one["node vitest"][1], one
    still = [row for row in themes.capacity_view(_cap(STILL)).card_rows() if row.leftover is not None][0]
    assert still.right == "still running · Force stop" and "force stop it: you are asked first" in still.tip, still
    busy = [row for row in themes.capacity_view(_cap(STOPPING)).card_rows() if row.leftover is not None][0]
    assert busy.right == "stopping…" and "asked first" not in busy.tip, busy
    # The full list keeps the fact (the class word and the size), not the action.
    listed = [row for row in themes.capacity_view(_cap(PROVEN)).rows if row.group == "leftovers"][0]
    assert listed.right == "left behind · 1.3 GB", listed
    for theme in ("apple", "dense", "cards"):
        drawn = [d["text"] for d in base._paint(base._cap_blocks(theme, _snap(_cap(PROVEN), menu_theme=theme)))]
        assert "1.3 GB · Stop" in drawn and "left behind · 1.3 GB" not in drawn, (theme, drawn)


# ---------------------------------------------------------------------------
# the sheets
# ---------------------------------------------------------------------------


def test_the_sheets_say_what_why_and_what_the_button_does_and_nothing_else() -> None:
    """Built from the label, the size, the process count, the class and the evidence. A
    canary planted in every other field of the Leftover (its session name, which the engine
    may fill from a folder) and the identity reach no sheet."""
    planted = replace(PROVEN, session=f"/work/orbit-{CANARY}", pid=7_777_701, start_us=9_191_919_191)
    other = replace(PROVEN2, session=f"{CANARY}-two", pid=7_777_702, start_us=9_292_929_292)
    one = themes.capacity_stop_sheet(planted)
    every = themes.capacity_stop_all_sheet((planted, other))
    force = themes.capacity_force_stop_sheet(replace(planted, stop_state="still_running"))
    for title, message, ok in (one, every, force):
        whole = "\n".join((title, message, ok))
        for leak in (CANARY, "/work", "7777701", "7777702", "9191919191", "9292929292"):
            assert leak not in whole, (leak, whole)
        assert "node vitest" in whole and "1.3 GB" in whole and "left by orbit-7c, which ended 14:02" in whole, whole
    assert one == ("Stop node vitest?", one[1], "Stop"), one
    assert "3 processes" in one[1] and "forces nothing" in one[1], one[1]
    assert every[0] == "Stop 2 leftovers?" and every[2] == "Stop 2", every
    for part in ("node vite: 200 MB", "its session ended 14:02", "1.5 GB together", "forces nothing"):
        assert part in every[1], (part, every[1])
    assert force[0] == "Force stop node vitest?" and force[2] == "Force stop", force
    assert "children at once" in force[1] and "Unsaved work in them is lost" in force[1], force[1]
    assert "forces nothing" not in force[1] and "Unsaved work" not in one[1], (one[1], force[1])
    # The reason is only as strong as what the panel knows. A proven one has a reason nobody
    # is waiting. A big or a listed one has none: "origin unknown" presented as "why nobody
    # is waiting for it" would be an unknown offered as evidence for stopping something.
    assert "Why nobody seems to be waiting for it: left by orbit-7c, which ended 14:02." in one[1], one[1]
    for weak in (BIG, LISTED):
        _t, said, _ok = themes.capacity_stop_sheet(weak)
        assert "Why nobody" not in said, said
        assert "cannot tell whether anything still needs it" in said and weak.evidence in said, said


def test_no_field_but_the_label_and_the_evidence_reaches_any_layout() -> None:
    """A Leftover's session name can come from a folder, and its identity is not for reading:
    with a canary in the session and unusual numbers in the identity, no row, tooltip,
    accessibility label or drawn string of any layout carries either (trap 2.9)."""
    planted = (replace(PROVEN, session=f"/work/orbit-{CANARY}", pid=7_777_701, start_us=9_191_919_191),
               replace(BIG, session=f"{CANARY}-big", pid=7_777_702, start_us=9_292_929_292),
               replace(LISTED, session=f"{CANARY}-listed", pid=7_777_703, start_us=9_393_939_393))
    leaks = (CANARY, "/work", "7777701", "7777702", "7777703", "9191919191", "9292929292", "9393939393")
    snap = _snap(_cap(*planted))
    seen: list[str] = []

    def tips(items: Any) -> list[str]:
        out: list[str] = []
        for item in items:
            if item is None or not hasattr(item, "_menuitem"):
                continue
            out.append(str(item._menuitem.toolTip() or ""))
            try:
                out += tips(list(item.values()))
            except Exception:
                pass
        return out

    with _app(False) as (app, _sub, _asked):
        for theme in ("glance", "classic", "tail"):
            seen += base._layout_text(app, theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
        for detail in (True, False):
            seen += tips(app._capacity_items(snap, detail=detail))
    drawn, block = _strip_text(snap)
    seen += drawn + [block.tooltip, block.ax]
    for theme in ("apple", "dense", "cards"):
        blocks = base._cap_blocks(theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
        seen += [d["text"] for d in base._paint(blocks)] + [b.tooltip for b in blocks] + [b.ax for b in blocks]
    whole = "\n".join(seen)
    assert "node vitest" in whole and "left by orbit-7c, which ended 14:02" in whole and "origin unknown" in whole
    found = [leak for leak in leaks if leak in whole]
    assert not found, (found, [line for line in seen if any(leak in line for leak in found)])


# ---------------------------------------------------------------------------
# width, height, budget, title, purity
# ---------------------------------------------------------------------------


def test_a_very_long_label_cannot_widen_the_menu() -> None:
    """A 200-character label and evidence stay inside the native title cap, the 360 pt cards
    and the strip; the row keeps its size, and the sheet's title stays one short line."""
    long_left = replace(PROVEN, label="node " + "W" * 200, evidence="its session ended 14:02 " + "M" * 200)
    snap = _snap(_cap(long_left, replace(PROVEN2, label="M" * 150)))
    with _app(False) as (app, _sub, _asked):
        for items in (app._capacity_items(snap), app._capacity_items(snap, detail=True)):
            titles = base._titles(items)
            wide = [(t, base._menu_width(t)) for t in titles if base._menu_width(t) > card_base.MENU_TITLE_W + 0.5]
            assert not wide, wide
        row = _items_by_prefix(app._capacity_items(snap, detail=True), "Stop node W")
        assert row and str(row[0].title).endswith("  1.3 GB"), [str(r.title) for r in row]
    for theme in ("apple", "dense", "cards"):
        drawn = base._paint(base._cap_blocks(theme, replace(snap, settings={**snap.settings, "menu_theme": theme})))
        assert drawn and not [d for d in drawn if d["x1"] > card_base.W - 10 or d["x0"] < 0], theme
    drawn, _ = _strip_text(snap)
    with base._belkins_sandbox():
        belkins_theme.build(snap, NOW, themes.ThemeActions())
        assert all(d["x1"] <= card_base.W - 10 for d in base._paint([base._strip(snap)]))
    assert len(themes.capacity_stop_sheet(long_left)[0]) <= 70


def test_the_card_block_stays_within_130pt_with_two_leftovers_and_a_runaway() -> None:
    """At most two alarm rows under one heading, the rest counted, inside 130 pt in every card
    layout; with a two-line sentence, the panel over its cap and a stale reading too."""
    run = Runaway(pid=102, start_us=2, label="node webpack", owner="orbit-7c", rule="fast", footprint=4 * GIB)
    reason = "Memory pressure has read warning with room for 2 more sessions of about 500 MB; 18.1 GB in swap."
    for over in ({}, {"state": capacity.STATE_SWAPPING, "states": (capacity.STATE_SWAPPING,), "reason": reason},
                 {"reason": reason, "self_over_cap": True, "stale": True}):
        cap = _cap(PROVEN, BIG, runaways=(run,), **over)
        view = themes.capacity_view(cap)
        alarms = [r for r in view.card_rows() if r.group in ("runaways", "leftovers", "self")]
        assert 1 <= len(alarms) <= 2, [r.group for r in view.card_rows()]
        assert view.card_more == 4 - len(alarms) if over.get("self_over_cap") else view.card_more == 3 - len(alarms)
        for theme in ("apple", "dense", "cards"):
            blocks = base._cap_blocks(theme, _snap(cap, menu_theme=theme))
            height = sum(b.height for b in blocks)
            assert 0 < height <= 130.0, (theme, over.keys(), height)
            drawn = [d["text"] for d in base._paint(blocks)]
            assert f"+{view.card_more} more" in drawn, (theme, drawn)
            headings = [t for t in drawn if t in ("Runaways", "Leftovers", "Left behind", "Runaways and leftovers")]
            assert len(headings) == 1, (theme, headings)
    assert themes.capacity_view(_cap(PROVEN, runaways=(run,))).card_heading == "Runaways and leftovers"


def test_hub_strip_stays_36pt_and_the_hub_inside_760pt_with_leftovers() -> None:
    """No new height in the default layout: the strip is 36 pt with a leftover's pill, and the
    rich Hub stays inside its 760 pt budget in every view."""
    import test_ui_excellence as uix

    with base._belkins_sandbox():
        for view in ("luxury", "detailed", "bento", "cleanmymac"):
            snap = replace(uix._rich_snapshot(hub_view=view, with_update=True, with_agy=True),
                           capacity=_cap(PROVEN, PROVEN2, PROVEN3, BIG, LISTED))
            blocks = belkins_theme.build(snap, NOW, themes.ThemeActions())
            vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
            strip = [b for b in vis if (b.key or "").endswith("-cap-strip")]
            assert len(strip) == 1 and strip[0].height == 36.0, (view, strip)
            if view == "luxury":
                assert sum(b.height for b in vis) <= 760.0, sum(b.height for b in vis)


def test_default_title_is_unchanged_by_leftovers() -> None:
    import test_regressions as reg

    with _app(False) as (app, _sub, _asked):
        for start in (reg._ux_quiet_claude_snapshot(), _snap(None)):
            want = app.render_title(start)
            for cap in (_cap(PROVEN), _cap(STOPPING, LISTED), _cap(STILL, BIG, LIKELY)):
                assert app.render_title(replace(start, capacity=cap)) == want


def test_builders_and_clicks_read_no_process_and_do_no_io() -> None:
    """Builders and click handlers run on the AppKit thread: with every door to a process or a
    file booby-trapped they still draw, ask and send. The worker takes the fresh verdict."""
    snap = _snap(_cap(PROVEN, PROVEN2, STILL, LISTED), menu_theme="apple")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("capacity builder touched a process or a file")

    patched = [
        (builtins, "open"), (subprocess, "Popen"), (os, "getcwd"), (os, "listdir"), (os, "scandir"),
        (os, "kill"), (os, "stat"), (procs, "default_table"), (capacity, "default_table"),
        (procs.LibprocTable, "pids"), (procs.LibprocTable, "argv"), (procs.LibprocTable, "cwd"),
        (procs.LibprocTable, "path"), (procs.LibprocTable, "host"), (procs.LibprocTable, "info"),
    ]
    with _app(True) as (app, submitted, _asked):
        with base._belkins_sandbox():
            belkins_theme.build(snap, NOW, themes.ThemeActions())
            # Where the pill is drawn is measured from a paint, before the doors are shut: the
            # paint reads the theme's save file, which is the painter's business, not a click's.
            pill_x = _pill_x(belkins_theme._hub_capacity_strip_block(snap, themes.ThemeActions()), "Stop 2")
            saved = [(obj, name, getattr(obj, name)) for obj, name in patched]
            try:
                for obj, name, _orig in saved:
                    setattr(obj, name, boom)
                items = app._capacity_items(snap, detail=True)
                for theme in ("apple", "dense", "cards"):
                    assert base._cap_blocks(theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
                block = belkins_theme._hub_capacity_strip_block(snap, app._theme_actions(snap))
                block.on_click_x(pill_x)
                for row in _items_by_prefix(items, "Stop") + _items_by_prefix(items, "Force stop"):
                    row.callback(row)
            finally:
                for obj, name, orig in saved:
                    setattr(obj, name, orig)
        assert submitted and all(name in ("capacity_stop", "capacity_force_stop") for name, _p in submitted), submitted


def test_a_theme_click_waits_for_the_menu_to_close() -> None:
    """A theme block's action runs inside the menu's tracking loop. The app defers the sheet
    to a timer in the default run loop mode, which does not run while a menu tracks, so the
    sheet never sits on top of an open menu: the wired action asks nothing by itself."""
    asked: list[Any] = []
    app = app_mod.CCUsageWidgetApp(confirm=lambda *a: asked.append(a) or False)
    try:
        app._theme_actions(_snap(_cap(PROVEN))).capacity_stop((PROVEN,))
        app._theme_actions(_snap(_cap(STILL))).capacity_force_stop(STILL)
        assert asked == [], asked
        pending = getattr(app, "_after_menu_pending", [])
        assert len(pending) == 2 and all(t.is_alive() for t in pending), pending
        for timer in list(pending):
            timer.callback(timer)
        assert [a[0] for a in asked] == ["Stop node vitest?", "Force stop node vitest?"], asked
        assert getattr(app, "_after_menu_pending", None) == []
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(found: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)\(", source, flags=re.MULTILINE)
    names = {name for name, _ in found}
    return [name for name in declared if name not in names]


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
