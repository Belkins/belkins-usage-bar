"""The control room's join: one row per live session, and what it says when a part is
unknown (``SPEC-CAPACITY.md`` sections 13.2 and 13.3).

What each test defends, and why it matters to the person reading the row:

===  ==================================================================  ===============================================================
 1   memory belongs to (pid, process start), never to a pid alone        :func:`test_memory_joins_on_the_pid_and_the_process_start`
 2   spend is matched on the whole id; a missing row is never $0         :func:`test_spend_joins_on_the_whole_id_and_a_missing_row_is_never_zero`
 3   the account is the slot's alias; a pending pin is the next launch   :func:`test_the_account_is_the_slot_and_a_pending_pin_is_only_the_next_launch`
 4   the state words, in their order; an empty status is never idle      :func:`test_the_state_is_the_first_that_holds_and_empty_is_never_idle`
 5   durations are drawn in steps                                        :func:`test_durations_are_drawn_in_steps`
 6   needs-you first, then the drawn memory, ties to the older            :func:`test_rows_are_ordered_needs_you_first_then_by_the_drawn_memory`
     a drawn figure is held until a reading moves 50 MB: the order and     :func:`test_jitter_inside_twenty_megabytes_moves_no_figure_no_row_and_no_key`
     the numbers agree, jitter moves nothing, a real move re-sorts,         :func:`test_a_real_move_takes_the_new_figure_and_re_sorts`
     unknown is a dash, a reused pid does not inherit, helpers too          :func:`test_the_helpers_total_is_held_the_same_way`
 7   helpers are never rows                                              :func:`test_helpers_are_folded_and_never_rows`
 8   a canary in a folder, an argv, an environment or a branch leaks     :func:`test_a_canary_reaches_no_field_but_the_name_and_a_leaky_serializer_is_caught`
     nowhere but the session's own name, and a leaky serializer fails
 9   the JSON says null where a figure is unknown                        :func:`test_the_json_draws_unknown_as_null_never_zero`
===  ==================================================================  ===============================================================

Everything is synthetic: rows are plain namespaces, Capacity readings are built by hand
or by the real engine over a :class:`~cc_usage_widget.procs.StaticTable`. Names such as
``orbit-7c`` and folders such as ``/work/orbit`` are made up.

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_control_join.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, control, procs  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine, SessionLoad  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CANARY = "CONTROL_CANARY_5K8_do_not_leak"
NOW = time.mktime((2026, 12, 4, 18, 7, 0, 0, 0, -1))
"""A fixed local noon-ish instant: every clock this module's code reads is passed in."""
TODAY = time.strftime("%Y-%m-%d", time.localtime(NOW))
SID = "5909f788-aaaa-4000-8000-000000000001"
SID_TWIN = "5909f788-bbbb-4000-8000-000000000002"  # shares its first 8 characters with SID
ALIASES = {1: "main", 2: "studio", 3: "spare"}


def _account_of(slot: int | None) -> str:
    return ALIASES.get(slot, "") if slot is not None else ""


def _row(pid: int = 100, **over: Any) -> SimpleNamespace:
    base: dict[str, Any] = dict(
        pid=pid,
        cwd="/work/orbit",
        name="orbit-7c",
        status="busy",
        started_at=NOW - 7200,
        slot=1,
        pinned=False,
        mapped_slot=None,
        org_shifted=False,
        session_id=SID,
        latched_credits=False,
        hit_rate_limit=False,
        status_since=NOW - 60,
        entrypoint="cli",
        proc_start=NOW - 7200,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _load(pid: int = 100, start: float = NOW - 7200, footprint: int = 600 * MIB, **over: Any) -> SessionLoad:
    return SessionLoad(pid=pid, start_us=int(start * 1_000_000), name="orbit-7c", footprint=footprint, cpu_pct=12.5, procs=4, **over)


def _cap(*loads: SessionLoad, **over: Any) -> CapacitySnapshot:
    base: dict[str, Any] = dict(
        sampled_at=NOW - 2,
        machine=Machine(ram_total=48 * GIB, wanted=40 * GIB, available=7 * GIB),
        headroom=4,
        sessions=loads,
    )
    base.update(over)
    return CapacitySnapshot(**base)


def _spend(**by: Any) -> control.SpendToday:
    return control.SpendToday(day=TODAY, by_session=by)


def _join(rows: Any, cap: Any = None, spend: Any = None) -> tuple[control.SessionLine, ...]:
    return control.join_sessions(rows, cap, spend, account_of=_account_of, now=NOW)


# ---------------------------------------------------------------------------
# 1-3: identity, spend, account
# ---------------------------------------------------------------------------


def test_memory_joins_on_the_pid_and_the_process_start() -> None:
    """A session that ended can leave its pid to a stranger within the fleet's 60 s lag;
    the stranger's memory must not appear under the session's name (safety row 1)."""
    (same,) = _join([_row()], _cap(_load(start=NOW - 7200 + 1.5)))
    assert (same.footprint, same.cpu_pct, same.procs) == (600 * MIB, 12.5, 4), same
    # The pid was reused: the process at pid 100 started five minutes after the session did.
    (reused,) = _join([_row()], _cap(_load(start=NOW - 7200 + 300)))
    assert (reused.footprint, reused.cpu_pct, reused.procs) == (None, None, None), reused
    # Just outside the 2 s the two clocks may differ by.
    (outside,) = _join([_row()], _cap(_load(start=NOW - 7200 - 2.5)))
    assert outside.footprint is None, outside
    # The pid is not in this pass at all, or Capacity has no reading: unknown, not zero.
    (absent,) = _join([_row()], _cap(_load(pid=999)))
    (no_cap,) = _join([_row()], None)
    (failed,) = _join([_row()], _cap(_load(), ok=False))
    assert absent.footprint is None and no_cap.footprint is None and failed.footprint is None, (absent, no_cap, failed)
    # With procStart unknown, the pid in this pass is all there is (SPEC 13.3).
    (unknown_start,) = _join([_row(proc_start=None)], _cap(_load(start=NOW - 30)))
    assert unknown_start.footprint == 600 * MIB, unknown_start


def test_spend_joins_on_the_whole_id_and_a_missing_row_is_never_zero() -> None:
    """The menu's 8-character label is for display; joining on it hands one session's
    spend to another. A session with no row has spent nothing *that we know of*: it is
    ``None`` with a note saying why, never ``$0`` (SPEC 13.3)."""
    entry = control.SessionSpend(usd=12.34, tokens=5_000, unpriced_tokens=40, workflow_runs=3)
    (found,) = _join([_row()], None, _spend(**{SID: entry}))
    assert (found.usd, found.tokens, found.unpriced_tokens, found.workflow_runs, found.spend_note) == (12.34, 5_000, 40, 3, ""), found
    # Only the twin is in the store: the two share their first 8 characters, nothing more.
    (twin,) = _join([_row()], None, _spend(**{SID_TWIN: entry, SID[:8]: entry}))
    assert (twin.usd, twin.tokens, twin.spend_note) == (None, None, "none_yet"), twin
    # Missing row, three reasons, three notes, and never a zero.
    (helper,) = _join([_row(entrypoint="sdk-cli")], None, _spend())
    (off,) = _join([_row()], None, None)
    (stale_day,) = _join([_row()], None, control.SpendToday(day="1999-01-01", by_session={SID: entry}))
    (none_yet,) = _join([_row()], None, _spend())
    assert [(line.usd, line.spend_note) for line in (helper, off, stale_day, none_yet)] == [
        (None, "helper"), (None, "off"), (None, "off"), (None, "none_yet"),
    ], (helper, off, stale_day, none_yet)  # fmt: skip


def test_the_account_is_the_slot_and_a_pending_pin_is_only_the_next_launch() -> None:
    """A pinned session spends its profile's account; a default-login session spends the
    active account (the fleet gives it the active slot). A pending pin takes effect on the
    NEXT launch: shown as the account it would be a lie about where this session's quota
    goes (SPEC 13.3; the brief's "7 by mapping" was a probe artefact)."""
    pinned, default = _join([_row(pid=1, slot=2, pinned=True), _row(pid=2, slot=1, mapped_slot=3)])
    by_pid = {line.pid: line for line in (pinned, default)}
    assert (by_pid[1].account, by_pid[1].pinned, by_pid[1].next_account) == ("studio", True, ""), by_pid[1]
    assert (by_pid[2].account, by_pid[2].pinned, by_pid[2].next_account) == ("main", False, "spare"), by_pid[2]
    (unknown,) = _join([_row(slot=None)])
    assert unknown.account == "", unknown


# ---------------------------------------------------------------------------
# 4-5: state and duration
# ---------------------------------------------------------------------------


def test_the_state_is_the_first_that_holds_and_empty_is_never_idle() -> None:
    """``busy`` for hours is a background shell, not work; an unreported status is not
    ``idle`` (SPEC 13.3, the ``bswap status --json`` bug of SPEC 13.8)."""
    state = control.session_state
    cases = [
        (("busy", NOW - 10), {}, "working"),
        (("busy", NOW - 300), {}, "working"),
        (("busy", NOW - 301), {}, "background"),
        (("busy", None), {}, "working"),
        (("waiting", NOW - 5000), {}, "waiting"),
        (("shell", None), {}, "shell"),
        (("idle", None), {}, "idle"),
        (("", None), {}, ""),
        ((None, None), {}, ""),
        (("compacting", None), {}, ""),
        (("waiting", None), {"hit_rate_limit": True}, "limit"),
        (("waiting", None), {"hit_rate_limit": True, "latched_credits": True}, "credits"),
    ]
    for (status, since), flags, expected in cases:
        assert state(status, since, now=NOW, **flags) == expected, (status, since, flags, expected)
    (empty,) = _join([_row(status="", status_since=None)])
    assert (empty.status, empty.state) == ("", ""), empty
    (verbatim,) = _join([_row(status="compacting")])
    assert (verbatim.status, verbatim.state) == ("compacting", ""), verbatim
    # A limit's time is the stop record's own (the fleet's ``limit_since``), never the
    # status stamp; with no stop time there is no duration.
    (limited,) = _join([_row(status="waiting", hit_rate_limit=True)])
    assert (limited.state, limited.state_since) == ("limit", None), limited
    (timed,) = _join([_row(status="idle", hit_rate_limit=True, limit_since=NOW - 1900, status_since=NOW - 30)])
    assert (timed.state, timed.state_since) == ("limit", NOW - 1900), timed
    assert control.state_cell(timed, at=NOW) == "at a limit 30m+"
    (out,) = _join([_row(status="busy", latched_credits=True, limit_since=NOW - 3700)])
    assert (out.state, out.state_since) == ("credits", NOW - 3700), out
    assert control.state_cell(out, at=NOW) == "out of credits 1h"
    # The waiting row keeps its status stamp: limit_since is read only for a stop.
    (waiting,) = _join([_row(status="waiting", status_since=NOW - 1000, limit_since=NOW - 5000)])
    assert (waiting.state, waiting.state_since) == ("waiting", NOW - 1000), waiting


def test_durations_are_drawn_in_steps() -> None:
    """A row's text changes rarely: each step below is a literal of SPEC 13.3."""
    cases = [
        (None, ""), (-1, ""), (float("nan"), ""), (0, "<5m"), (299, "<5m"), (300, "5m+"), (899, "5m+"),
        (900, "15m+"), (1799, "15m+"), (1800, "30m+"), (3599, "30m+"), (3600, "1h"), (3 * 3600 + 59, "3h"),
        (47 * 3600 + 3599, "47h"), (48 * 3600, "2d"), (4 * 86400 + 5, "4d"),
    ]  # fmt: skip
    for seconds, expected in cases:
        assert control.duration_bucket(seconds) == expected, (seconds, expected)


# ---------------------------------------------------------------------------
# 6-7: order and helpers
# ---------------------------------------------------------------------------


def test_rows_are_ordered_needs_you_first_then_by_the_drawn_memory() -> None:
    """Credits and limit, then the longest wait, then the drawn memory itself, largest
    first; unknown memory last; an exact tie to the older. 940 MB above 900 MB although the
    900 MB session is older: inside one 100 MB step the column used to read out of order."""
    rows = [
        _row(pid=1, status="busy", proc_start=NOW - 100),
        _row(pid=2, status="busy", proc_start=NOW - 900),
        _row(pid=3, status="waiting", status_since=NOW - 60),
        _row(pid=4, status="waiting", status_since=NOW - 3000),
        _row(pid=5, status="idle", proc_start=NOW - 50),
        _row(pid=6, status="idle", hit_rate_limit=True),
        _row(pid=7, status="busy", latched_credits=True),
        _row(pid=8, status="idle", proc_start=NOW - 40),
        _row(pid=9, status="shell", proc_start=NOW - 30),
        _row(pid=10, status="shell", proc_start=NOW - 3000),
    ]
    loads = [
        _load(pid=1, start=NOW - 100, footprint=940 * MIB),
        _load(pid=2, start=NOW - 900, footprint=900 * MIB),
        _load(pid=3, start=NOW - 7200, footprint=100 * MIB),
        _load(pid=4, start=NOW - 7200, footprint=100 * MIB),
        _load(pid=5, start=NOW - 50, footprint=2 * GIB),
        _load(pid=9, start=NOW - 30, footprint=300 * MIB),  # the same figure as pid 10: the older first
        _load(pid=10, start=NOW - 3000, footprint=300 * MIB),
    ]
    order = [line.pid for line in _join(rows, _cap(*loads))]
    assert order == [7, 6, 4, 3, 5, 1, 2, 10, 9, 8], order


def test_the_sort_step_is_the_displays_own_hundred_megabytes() -> None:
    """Two sessions from a real evening: 718 MB, started later, and 633 MB, started earlier.
    In 256 MB steps both were step 2 and the older one came first, so the list read 633
    above 718 and looked unsorted. By the drawn figure the larger one leads."""
    rows = [_row(pid=1, status="idle", proc_start=NOW - 100), _row(pid=2, status="idle", proc_start=NOW - 900)]
    loads = [_load(pid=1, start=NOW - 100, footprint=718 * MIB), _load(pid=2, start=NOW - 900, footprint=633 * MIB)]
    assert [line.pid for line in _join(rows, _cap(*loads))] == [1, 2]


# The memory column the live panel drew on 4 December after the needs-you rows, in the
# order it drew them (age order inside each 100 MB step): 609 above 613, 468 above 524,
# 432 above 450. Row n is pid 101 + n; the earlier in this list, the older the session.
LIVE_MB = (810, 726, 609, 613, 468, 524, 470, 432, 450, 416, 258)
SETTINGS = {"capacity_enabled": True, "capacity_interval_seconds": 10}


def _live_rows() -> list[SimpleNamespace]:
    return [_row(pid=101 + n, status="busy", status_since=NOW - 9000, proc_start=NOW - 9000 + n)
            for n in range(len(LIVE_MB))]  # fmt: skip


def _live_room(mbs: Any, previous: Any = None, *, extra: Any = (), unknown: Any = ()) -> control.ControlRoom:
    """A room of the eleven live rows (plus *extra* rows) with the footprints *mbs*
    (MB, per row; a pid in *unknown* is not in the reading)."""
    rows = _live_rows() + list(extra)
    loads = [
        _load(pid=row.pid, start=row.proc_start, footprint=int(mb * MIB))
        for row, mb in zip(rows, mbs)
        if row.pid not in unknown
    ]
    return control.build(rows, _cap(*loads), None, None, account_of=_account_of, now=NOW, settings=SETTINGS,
                         previous=previous)  # fmt: skip


def _mbs(room: control.ControlRoom) -> list[Any]:
    return [None if line.footprint is None else line.footprint // MIB for line in room.sessions]


def test_the_live_column_reads_in_exact_descending_order() -> None:
    """The eleven figures of 4 December come out in exactly descending order of what is
    drawn, and the drawn figures are the readings themselves on a first build."""
    room = _live_room(LIVE_MB)
    assert _mbs(room) == [810, 726, 613, 609, 524, 470, 468, 450, 432, 416, 258], _mbs(room)
    assert [control.memory_cell(line) for line in room.sessions][:4] == ["810 MB", "726 MB", "613 MB", "609 MB"]


def test_jitter_inside_twenty_megabytes_moves_no_figure_no_row_and_no_key() -> None:
    """Two hundred builds chained through *previous*, every row moving at random inside
    20 MB of its first reading: what is drawn, the order and the display key never change.
    609 and 613 MB are 4 MB apart: ordered by the exact reading they would trade places."""
    import random

    rng = random.Random(20261204)
    first = _live_room(LIVE_MB)
    room = first
    flips = 0
    for _ in range(200):
        mbs = [mb + rng.uniform(-20, 20) for mb in LIVE_MB]
        flips += (mbs[2] > mbs[3]) != (LIVE_MB[2] > LIVE_MB[3])
        room = _live_room(mbs, room)
        assert _mbs(room) == _mbs(first), _mbs(room)
        assert [line.pid for line in room.sessions] == [line.pid for line in first.sessions]
        assert control.display_key(room) == control.display_key(first)
    assert flips >= 20, flips  # the fixture really does cross the 609/613 pair


def test_a_few_megabytes_of_jitter_never_move_a_row() -> None:
    """Review S9 under the hold: two working rows near each other (1995 to 2005 MB against
    1960 MB, either side of the old 2000 MB edge) never change places or the display key,
    built a hundred times through the room before."""
    rows = [_row(pid=1, proc_start=NOW - 100), _row(pid=2, proc_start=NOW - 900)]  # 2 is older

    def room(a_mb: float, b_mb: float, previous: Any) -> control.ControlRoom:
        loads = (_load(pid=1, start=NOW - 100, footprint=int(a_mb * MIB)),
                 _load(pid=2, start=NOW - 900, footprint=int(b_mb * MIB)))
        return control.build(rows, _cap(*loads), None, None, account_of=_account_of, now=NOW, settings=SETTINGS,
                             previous=previous)  # fmt: skip

    first = room(1995, 1960, None)
    assert [line.pid for line in first.sessions] == [1, 2], "the larger first"
    prev = first
    for n in range(100):
        prev = room(2005 if n % 2 else 1995, 1960 + (3 if n % 3 else -3), prev)
        assert [line.pid for line in prev.sessions] == [1, 2], (n, _mbs(prev))
        assert control.display_key(prev) == control.display_key(first), n


def test_a_real_move_takes_the_new_figure_and_re_sorts() -> None:
    """One row grows by 60 MB (416 to 476 MB) while the others jitter inside 20 MB: that
    row alone draws its new figure, and it moves above 470 and 468. The hold's edge is a
    literal: 49 MB away is held, 50 MB is taken."""
    first = _live_room(LIVE_MB)
    jittered = [mb + (15 if n % 2 else -15) for n, mb in enumerate(LIVE_MB)]
    moved = list(jittered)
    moved[9] = 416 + 60
    room = _live_room(moved, first)
    assert _mbs(room) == [810, 726, 613, 609, 524, 476, 470, 468, 450, 432, 258], _mbs(room)
    assert control.display_key(room) != control.display_key(first)
    # A real move that stays inside one old 100 MB step (810 to 760 MB both round to 8) and
    # moves no row: the drawn figure changes, so the key must, or the old room stays up.
    down = list(LIVE_MB)
    down[0] = 760
    lowered = _live_room(down, first)
    assert _mbs(lowered)[0] == 760 and [line.pid for line in lowered.sessions] == [line.pid for line in first.sessions]
    assert control.display_key(lowered) != control.display_key(first)
    for delta, drawn in ((49, 416), (-49, 416), (50, 466), (-50, 366)):
        edge = list(LIVE_MB)
        edge[9] = 416 + delta
        got = {line.pid: line.footprint // MIB for line in _live_room(edge, first).sessions}[110]
        assert got == drawn, (delta, got)


def test_an_unknown_reading_draws_a_dash_never_the_held_figure() -> None:
    """What was not read is not drawn: a row held at 613 MB whose process is missing from
    the next reading draws a dash and goes to the end, not 613 MB."""
    first = _live_room(LIVE_MB)
    room = _live_room(LIVE_MB, first, unknown=(104,))
    by_pid = {line.pid: line for line in room.sessions}
    assert by_pid[104].footprint is None and control.memory_cell(by_pid[104]) == control.DASH, by_pid[104]
    assert room.sessions[-1].pid == 104, [line.pid for line in room.sessions]
    # Read again, it takes the fresh figure: nothing was held across the unknown pass.
    back = _live_room([*LIVE_MB[:3], 640, *LIVE_MB[4:]], room)
    assert {line.pid: line.footprint for line in back.sessions}[104] == 640 * MIB


def test_a_reused_pid_does_not_inherit_the_held_figure() -> None:
    """The hold is per (pid, process start): a new process on the same pid draws its own
    reading, even 20 MB from the old one's figure."""
    first = control.build([_row(pid=100, proc_start=NOW - 7200)], _cap(_load(pid=100, start=NOW - 7200, footprint=600 * MIB)),
                          None, None, account_of=_account_of, now=NOW, settings=SETTINGS)  # fmt: skip
    same = control.build([_row(pid=100, proc_start=NOW - 7200)], _cap(_load(pid=100, start=NOW - 7200, footprint=620 * MIB)),
                         None, None, account_of=_account_of, now=NOW, settings=SETTINGS, previous=first)  # fmt: skip
    assert same.sessions[0].footprint == 600 * MIB, "control: the same process holds"
    reused = control.build([_row(pid=100, proc_start=NOW - 60)], _cap(_load(pid=100, start=NOW - 60, footprint=620 * MIB)),
                           None, None, account_of=_account_of, now=NOW, settings=SETTINGS, previous=first)  # fmt: skip
    assert reused.sessions[0].footprint == 620 * MIB, reused.sessions[0]


def test_the_helpers_total_is_held_the_same_way() -> None:
    """The helpers line (count and memory) must not flap either: the total drawn is held
    until the fresh total moves 50 MB, and an unknown helper makes it unknown."""
    def room(mbs: Any, previous: Any = None, unknown: Any = ()) -> control.ControlRoom:
        rows = [_row(pid=1)] + [_row(pid=10 + n, entrypoint="sdk-cli", proc_start=NOW - 600) for n in range(len(mbs))]
        loads = [_load(pid=1)] + [_load(pid=10 + n, start=NOW - 600, footprint=int(mb * MIB))
                                  for n, mb in enumerate(mbs) if 10 + n not in unknown]
        return control.build(rows, _cap(*loads), None, None, account_of=_account_of, now=NOW, settings=SETTINGS,
                             previous=previous)  # fmt: skip

    first = room([146, 146, 146, 146])
    assert first.helpers_footprint == 584 * MIB
    assert control.helpers_line(first) == "4 helper sessions · 584 MB · spend not recorded"
    # Each helper drifts 12 MB the same way: 48 MB on the total, held.
    drift = room([158, 158, 158, 158], first)
    assert drift.helpers_footprint == 584 * MIB, drift.helpers_footprint // MIB
    assert control.helpers_line(drift) == control.helpers_line(first)
    assert control.display_key(drift) == control.display_key(first)
    assert control.to_json(drift)["helpers"] == {"count": 4, "footprint": 584 * MIB}
    # 13 MB each is 52 MB on the total: the fresh total is drawn.
    grown = room([159, 159, 159, 159], first)
    assert grown.helpers_footprint == 636 * MIB, grown.helpers_footprint // MIB
    assert control.helpers_line(grown) == "4 helper sessions · 636 MB · spend not recorded", control.helpers_line(grown)
    assert control.to_json(grown)["helpers"] == {"count": 4, "footprint": 636 * MIB}
    assert control.display_key(grown) != control.display_key(first)
    # One helper not read: the total is unknown, never the held one.
    blind = room([146, 146, 146, 146], first, unknown=(12,))
    assert blind.helpers_footprint is None
    assert control.helpers_line(blind) == "4 helper sessions · memory not read · spend not recorded"


def test_helpers_are_folded_and_never_rows() -> None:
    """Another tool's ``sdk`` sessions write no transcript we read: they are counted and
    weighed in one line, never listed as a person's sessions, and their spend is "helper"."""
    room = control.build(
        [_row(pid=1), _row(pid=2, entrypoint="sdk-cli", name="relay"), _row(pid=3, entrypoint="sdk-ts")],
        _cap(_load(pid=1), _load(pid=2, footprint=148 * MIB), _load(pid=3, footprint=150 * MIB)),
        _spend(),
        control.QuotaGate(default_has_room=True, rooms=(1, 1)),
        account_of=_account_of,
        now=NOW,
        settings={"capacity_interval_seconds": 10},
    )
    assert [line.pid for line in room.sessions] == [1], room.sessions
    assert sorted(line.pid for line in room.helpers) == [2, 3], room.helpers
    assert all(line.helper and line.spend_note == "helper" for line in room.helpers), room.helpers
    assert control.to_json(room)["helpers"] == {"count": 2, "footprint": 298 * MIB}


# ---------------------------------------------------------------------------
# 8-9: privacy and the JSON
# ---------------------------------------------------------------------------


def _host() -> HostSample:
    return HostSample(
        ram_total=48 * GIB, free=1 * GIB, purgeable=1 * GIB, inactive=12 * GIB, file_backed=5 * GIB,
        compressor_occupied=9 * GIB, compressor_stored=57 * GIB, swap_used=18 * GIB, swap_total=20 * GIB,
        pressure=procs.PRESSURE_NORMAL, load1=6.0, load5=7.0, load15=8.0, ncpu=18, cpu_idle_ticks=700,
        cpu_total_ticks=1000, thermal="nominal", disk_free=600 * GIB, disk_total=1800 * GIB,
    )  # fmt: skip


def _canary_world() -> tuple[list[SimpleNamespace], CapacitySnapshot]:
    """A session whose folder, name, argv, environment and branch all carry the canary.
    The registry name is the session's own label and is shown; nothing else may be."""
    cwd = f"/clients/{CANARY}/orbit"
    table = StaticTable(
        {
            100: dict(
                ppid=50, uid=UID, ruid=UID, start_us=int((NOW - 7200) * 1_000_000), footprint=600 * MIB,
                resident=300 * MIB, argv=("claude", "--api-key", CANARY), path="/opt/claude/versions/9.9.9",
                cwd=cwd, env={"TOKEN": CANARY, "GIT_BRANCH": f"feature/{CANARY}"}, comm="9.9.9",
            ),
            101: dict(
                ppid=100, uid=UID, ruid=UID, start_us=int((NOW - 7000) * 1_000_000), footprint=100 * MIB,
                resident=50 * MIB, argv=("node", "/srv/app/server.js", f"--token={CANARY}"),
                path="/opt/node/bin/node", cwd=cwd,
            ),
        },
        _host(),
    )  # fmt: skip
    cap = capacity.CapacityEngine(table, clock=lambda: NOW - 2, self_pid=1).sample(
        [SimpleNamespace(pid=100, name=f"orbit-{CANARY}", status="busy", cwd=cwd)]
    )
    row = _row(
        name=f"orbit-{CANARY}",
        cwd=cwd,
        argv=("claude", "--api-key", CANARY),
        environ={"TOKEN": CANARY},
        branch=f"feature/{CANARY}",
        git_branch=f"feature/{CANARY}",
        mapped_email=f"{CANARY}@example.com",
    )
    return [row], cap


def _leaks(value: Any, path: str = "") -> list[str]:
    """Every path in a JSON-shaped value whose text carries the canary, except a session's name."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            found.extend(_leaks(item, f"{path}.{key}"))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found.extend(_leaks(item, f"{path}[{index}]"))
    elif CANARY in str(value) and not re.fullmatch(r"\.sessions\[\d+\]\.name", path):
        found.append(path)
    return found


def _room_leaks(room: control.ControlRoom) -> list[str]:
    found: list[str] = []
    for group in ("sessions", "helpers"):
        for index, line in enumerate(getattr(room, group)):
            for item in dataclasses.fields(line):
                if item.name != "name" and CANARY in repr(getattr(line, item.name)):
                    found.append(f"{group}[{index}].{item.name}")
    for name in ("start", "spend_day", "notes"):
        if CANARY in repr(getattr(room, name)):
            found.append(name)
    return found


def test_a_canary_reaches_no_field_but_the_name_and_a_leaky_serializer_is_caught() -> None:
    """Principle 5 and safety row 9: a folder names a client, an argv or an environment
    holds a token, a branch names a deal. The model holds a place (the folder's own name)
    and a label, and its JSON is an allow-list. A serializer that adds one forbidden field
    must make this very check fail, or the check proves nothing."""
    rows, cap = _canary_world()
    assert cap.ok and cap.sessions and cap.sessions[0].pid == 100, cap.notes
    room = control.build(
        rows,
        cap,
        _spend(**{SID: control.SessionSpend(usd=1.0, tokens=10)}),
        control.QuotaGate(default_alias="main", default_has_room=True, rooms=(1, 2), window="5h", pct=40.0),
        account_of=_account_of,
        now=NOW,
        settings={"capacity_interval_seconds": 10},
    )
    (line,) = room.sessions
    assert line.footprint == 700 * MIB and line.place == "orbit", line  # the join did run
    assert CANARY in line.name, "the session's own label is shown"
    assert _room_leaks(room) == [], _room_leaks(room)
    out = control.to_json(room)
    assert _leaks(out) == [], _leaks(out)
    assert CANARY not in json.dumps(out).replace(json.dumps(line.name)[1:-1], ""), "the name is the only carrier"

    # The negative control: one forbidden field added by a careless serializer is caught.
    def leaky(room_: control.ControlRoom) -> dict[str, Any]:
        data = control.to_json(room_)
        data["sessions"][0]["cwd"] = rows[0].cwd
        return data

    assert _leaks(leaky(room)) == [".sessions[0].cwd"], _leaks(leaky(room))
    # And the model-side check catches a place that is the whole folder.
    assert _room_leaks(dataclasses.replace(room, sessions=(dataclasses.replace(line, place=rows[0].cwd),))) == ["sessions[0].place"]


def test_the_json_draws_unknown_as_null_never_zero() -> None:
    """An agent reading ``bswap.control/1`` must be able to tell "spent nothing" from
    "not counted", and "no memory read" from "0 bytes"."""
    room = control.build(
        [_row(pid=1), _row(pid=2, session_id="other", status="")],
        _cap(_load(pid=1)),
        _spend(**{SID: control.SessionSpend(usd=0.0, tokens=10, unpriced_tokens=10)}),
        control.QuotaGate(),
        account_of=_account_of,
        now=NOW,
        settings={"capacity_interval_seconds": 10},
    )
    by_pid = {item["session_id"]: item for item in control.to_json(room)["sessions"]}
    priced, missing = by_pid[SID], by_pid["other"]
    assert (priced["spend"], priced["spend_note"], priced["flags"]) == (0.0, "", ["unpriced"]), priced
    assert (missing["spend"], missing["spend_note"], missing["footprint"], missing["cpu_pct"], missing["procs"]) == (
        None, "none_yet", None, None, None,
    ), missing  # fmt: skip
    assert (missing["status"], missing["state"]) == ("", ""), missing
    assert priced["session_id"] == SID, "a session id appears in full in the JSON for agents"


# ---------------------------------------------------------------------------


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
