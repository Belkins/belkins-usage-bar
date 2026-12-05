"""The control room on the worker (``SPEC-CAPACITY.md`` sections 13.2 and 13.3).

The worker builds one :class:`~cc_usage_widget.control.ControlRoom` from the fleet rows,
the latest Capacity reading, the day's spend index and the quota gate, and hands it to
every surface as ``UiSnapshot.control``. What each test defends:

===  ====================================================================  ==============================================================
 1   the room rides on the publish, joined from the snapshot's own parts   :func:`test_the_room_rides_on_the_publish_joined_from_the_snapshot`
 2   spend comes from the whole day's index, not the top five              :func:`test_spend_comes_from_the_whole_days_index_not_the_top_five`
 3   jitter below the steps never republishes or swaps the room            :func:`test_jitter_below_the_steps_never_republishes`
 4   time alone republishes when a step passes, and only then              :func:`test_time_republishes_only_when_a_step_passes`
 5   time republishes only what a row draws, never a helper's age          :func:`test_time_republishes_only_what_a_row_draws`
 6   ten thousand sessions coming and going leave nothing behind           :func:`test_ten_thousand_sessions_coming_and_going_leave_nothing_behind`
 7   a build that raises is one log line, by type, and nothing private     :func:`test_a_build_that_raises_is_one_log_line_and_nothing_private`
 8   a failing build publishes no room and the tick stays quiet            :func:`test_a_failing_build_publishes_no_room_and_the_tick_stays_quiet`
 9   the quota gate is counted with the helpers the title counts with      :func:`test_the_quota_gate_counts_with_the_titles_own_helpers`
10   the gate's next reset is the title's, on the worker's own clock       :func:`test_the_gates_next_reset_is_the_titles_on_the_workers_clock`
===  ====================================================================  ==============================================================

Nothing here reads a live process or signals one: the fleet rows, the Capacity readings
and the accounts are built by hand with synthetic names (``orbit-7c``, ``/work/orbit``).

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_control_worker.py
"""

from __future__ import annotations

import gc
import os
import re
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="control-worker-test-"))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import control, fleet  # noqa: E402
from cc_usage_widget.attribution import Attribution, AttributionStore  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine, SessionLoad  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    SETTINGS_DEFAULTS,
    VENDOR_CLAUDE,
    AccountRow,
    DayRollup,
    ModelUsage,
    local_day_key,
    normalize_settings,
)
from cc_usage_widget.pricing import DEFAULT_PRICING  # noqa: E402

GIB = 1024**3
MIB = 1024**2
CANARY = "CONTROL_CANARY_3Z1_do_not_leak"
FABLE = "claude-fable-5-20260514"


def _sid(n: int) -> str:
    return f"{n:08x}-aaaa-4000-8000-{n:012x}"


def _session(pid: int, *, status: str = "busy", since: float | None = None, slot: int = 1, **over: Any) -> fleet.SessionRow:
    now = time.time()
    base: dict[str, Any] = dict(
        pid=pid,
        cwd="/work/orbit",
        name=f"orbit-{pid}",
        status=status,
        started_at=now - 3600,
        slot=slot,
        session_id=_sid(pid),
        status_since=now - 30 if since is None else since,
        entrypoint="cli",
        proc_start=float(int(now - 3600)),
    )
    base.update(over)
    return fleet.SessionRow(**base)


def _load(row: fleet.SessionRow, footprint: int) -> SessionLoad:
    return SessionLoad(pid=row.pid, start_us=int((row.proc_start or 0) * 1_000_000), name=row.name, footprint=footprint)


def _cap(*loads: SessionLoad, headroom: int = 4, **over: Any) -> CapacitySnapshot:
    base: dict[str, Any] = dict(
        sampled_at=time.time(),
        machine=Machine(ram_total=48 * GIB, wanted=40 * GIB, available=7 * GIB, pressure="normal"),
        headroom=headroom,
        state="calm",
        sessions=loads,
    )
    base.update(over)
    return CapacitySnapshot(**base)


def _accounts() -> tuple[AccountRow, ...]:
    return (
        AccountRow(slot=1, alias="main", email="pat@example.com", is_active=True, five_hour_pct=42.0, seven_day_pct=10.0),
        AccountRow(slot=2, alias="studio", email="sam@example.com", is_active=False, five_hour_pct=95.0, seven_day_pct=20.0,
                   five_hour_resets_at="00:00"),  # fmt: skip
    )


def _worker(**snap: Any) -> tuple[app_mod.BackgroundWorker, list[Any]]:
    published: list[Any] = []
    accounts = snap.pop("accounts", _accounts())
    settings = snap.pop("settings", None) or normalize_settings(dict(SETTINGS_DEFAULTS))
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(
            settings=settings,
            accounts=accounts,
            active=next((row for row in accounts if row.is_active), None),
            **snap,
        ),
        sources=(),
    )
    return worker, published


def _capture_log() -> tuple[list[str], Any]:
    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    return lines, saved


# ---------------------------------------------------------------------------


def test_the_room_rides_on_the_publish_joined_from_the_snapshot() -> None:
    """Every surface reads one object; it is built on the worker from the parts the
    snapshot already carries, and it costs no publish of its own."""
    rows = (_session(100), _session(200, status="waiting", slot=2, pinned=True), _session(300, entrypoint="sdk-cli"))
    worker, published = _worker(sessions=rows, capacity=_cap(_load(rows[0], 900 * MIB), _load(rows[1], 300 * MIB)))
    worker._capacity_read_at = time.time()
    worker._publish(worker._snapshot)
    assert len(published) == 1
    room = published[0].control
    assert isinstance(room, control.ControlRoom), room
    assert [line.pid for line in room.sessions] == [200, 100], room.sessions  # waiting first
    assert [line.pid for line in room.helpers] == [300], room.helpers
    by_pid = {line.pid: line for line in room.sessions}
    assert (by_pid[100].account, by_pid[100].footprint) == ("main", 900 * MIB), by_pid[100]
    assert (by_pid[200].account, by_pid[200].pinned, by_pid[200].footprint) == ("studio", True, 300 * MIB), by_pid[200]
    # The spend store is off in this worker: every row says so, and none says $0.
    assert all((line.usd, line.spend_note) == (None, "off") for line in room.sessions), room.sessions
    assert room.start.verdict == "yes" and room.start.number == 4, room.start
    assert worker._snapshot.control is room


def test_spend_comes_from_the_whole_days_index_not_the_top_five() -> None:
    """The menu publishes the day's five dearest sessions; seven are live here, and the
    cheapest two must still show what they spent (measured 4 December: 8 of 8 matched
    only through the full index)."""
    today = local_day_key(time.time())
    store = AttributionStore(path=Path(os.environ["CC_USAGE_WIDGET_HOME"]) / "attribution-index.json")
    rows = tuple(_session(1000 + n) for n in range(7))
    store.merge(
        [
            (Attribution(vendor=VENDOR_CLAUDE, project="orbit", session=row.session_id),
             DayRollup(day=today, models={FABLE: ModelUsage(input=1_000_000 * (n + 1))}))
            for n, row in enumerate(rows)
        ]
    )  # fmt: skip
    worker, published = _worker(sessions=rows)
    worker._attribution = store
    worker._pricing = DEFAULT_PRICING
    worker._publish_attribution(today, 30)
    assert len(worker._cost_session_rows) == 5
    worker._publish(worker._snapshot)
    lines = published[-1].control.sessions
    assert len(lines) == 7 and all(line.usd is not None and line.usd > 0 and line.spend_note == "" for line in lines), lines
    assert sorted(line.tokens for line in lines) == [1_000_000 * n for n in range(1, 8)]
    # The store switched off takes the index with it: the rows say off, not $0.
    worker._set_attribution(False)
    worker._publish(worker._snapshot)
    assert all((line.usd, line.spend_note) == (None, "off") for line in published[-1].control.sessions)


def test_jitter_below_the_steps_never_republishes() -> None:
    """A publish is a full menu rebuild, and a rebuild of changing strings is the leak
    class seen on 4 December. Memory jitter under the 50 MB hold, spend under $0.10 and
    time inside a duration step must neither add a publish nor swap the room object. The
    hold works only because the worker builds through the room it published: a worker
    that built from fresh readings alone would republish on every wobble."""
    rows = (_session(100, status="waiting", since=time.time() - 400), _session(200))
    worker, published = _worker(sessions=rows)
    base = time.time()
    worker._spend_index = control.SpendToday(day=local_day_key(base), by_session={})

    def feed(i: int) -> None:
        wobble = 20 * MIB if i % 2 else -20 * MIB
        spend = 12.30 + (0.04 if i % 3 else -0.04)
        worker._capacity_read_at = time.time()
        worker._snapshot = replace(
            worker._snapshot,
            # 20 MB either side of 1000 and 2000 MB: 40 MB swings, inside the 50 MB hold.
            capacity=_cap(_load(rows[0], 1000 * MIB + wobble), _load(rows[1], 2000 * MIB - wobble)),
        )
        worker._spend_index = control.SpendToday(
            day=local_day_key(base),
            by_session={rows[0].session_id: control.SessionSpend(usd=spend, tokens=1000 + i)},
        )

    feed(0)
    worker._publish(worker._snapshot)
    first = published[-1].control
    assert first.sessions[0].usd is not None and first.sessions[0].footprint is not None, first
    count = len(published)
    for i in range(1, 400):
        feed(i)
        worker._control_tick()
    assert len(published) == count, f"{len(published) - count} publishes from jitter alone"
    # Other jobs keep publishing; the room they carry is the same object while nothing moved a step.
    rooms = []
    for i in range(400, 450):
        feed(i)
        worker._publish(worker._snapshot)
        rooms.append(published[-1].control)
    assert all(room is first for room in rooms), "the room was swapped for jitter"
    # The positive control: a real move (300 MB) does swap it.
    worker._snapshot = replace(worker._snapshot, capacity=_cap(_load(rows[0], 1300 * MIB), _load(rows[1], 2000 * MIB)))
    worker._publish(worker._snapshot)
    assert published[-1].control is not first


def test_time_republishes_only_when_a_step_passes() -> None:
    """``waiting 5m+`` turning ``15m+`` and a Capacity reading growing too old to show
    are changes nobody else would publish: the loop's tick does, once per step."""
    now = time.time()
    clock = [now]
    rows = (_session(100, status="waiting", since=now - 890),)
    worker, published = _worker(sessions=rows, capacity=_cap(_load(rows[0], GIB), sampled_at=now))
    worker._control_clock_fn = lambda: clock[0]
    worker._capacity_read_at = now
    worker._publish(worker._snapshot)
    count = len(published)

    def tick_at(at: float) -> bool:
        clock[0] = at
        return worker._control_tick()

    assert tick_at(now + 5) is False and len(published) == count
    assert tick_at(now + 11) is True and len(published) == count + 1  # 890 + 11 s is 15m+
    assert published[-1].control.sessions[0].state_since == now - 890
    assert tick_at(now + 12) is False and len(published) == count + 1, "one publish per step, not per tick"
    # The reading stops being answered: after 3 intervals of 10 s it is not current.
    assert tick_at(now + 30) is False
    assert tick_at(now + 31) is True
    assert "machine_stale" in published[-1].control.start.reasons, published[-1].control.start
    assert tick_at(now + 40) is False


T0 = time.mktime((2026, 12, 4, 15, 0, 0, 0, 0, -1))
"""A fixed local afternoon: every clock the worker reads in the tick tests is pinned to it."""


def _ticks(row: fleet.SessionRow, until: float, *, step: float = 7.0, builds: list[int] | None = None,
           **snap: Any) -> int:
    """Publish one room holding *row* at :data:`T0`, then tick every *step* seconds up to
    ``T0 + until`` on a pinned clock; how many publishes the ticks made. *builds*, when
    given, receives how many rooms the ticks built."""
    clock = [T0]
    worker, published = _worker(sessions=(row,), **snap)
    worker._control_clock_fn = lambda: clock[0]
    worker._publish(worker._snapshot)
    count = len(published)
    real = worker._build_control
    built = [0]

    def counting(*a: Any, **k: Any) -> Any:
        built[0] += 1
        return real(*a, **k)

    worker._build_control = counting  # type: ignore[method-assign]
    at = T0
    while at + step <= T0 + until:
        at += step
        clock[0] = at
        worker._control_tick()
    if builds is not None:
        builds.append(built[0])
    return len(published) - count


def test_time_republishes_only_what_a_row_draws() -> None:
    """A publish is a full menu rebuild. Time alone may cause one only when a row's drawn
    words change: helpers are drawn as a count and a memory figure, so their age and their
    busy stamp turning background are no change; a row with no status word draws a dash
    with no duration. A working row turning background at 300 s, a waiting row passing
    5 and 15 minutes, a stop at a limit passing 30 minutes: one publish each."""
    hour = 3600.0 + 60.0  # past 5m, 15m, 30m and the first hour
    builds: list[int] = []
    helper = _session(300, entrypoint="sdk-cli", since=T0 - 10, proc_start=float(int(T0 - 60)))
    assert _ticks(helper, hour, builds=builds) == 0, "a helper's age is drawn nowhere"
    idle_helper = _session(301, status="idle", entrypoint="sdk-cli", since=T0 - 10)
    assert _ticks(idle_helper, hour, builds=builds) == 0, "nor an idle helper's"
    blank = _session(100, status="", since=T0 - 10)
    assert _ticks(blank, hour, builds=builds) == 0, "a row with no status draws a dash, no duration"
    # Nothing drawn moved, so the tick did not even build a room to compare (clock_key).
    assert builds == [0, 0, 0], builds
    working = _session(100, since=T0 - 10)
    assert _ticks(working, 899.0 - 10.0) == 1, "working turns background at 300 s, once"
    waiting = _session(100, status="waiting", since=T0 - 10)
    assert _ticks(waiting, 1799.0 - 10.0) == 2, "waiting 5m+ and 15m+, one each"
    limited = _session(100, status="idle", since=T0 - 30, hit_rate_limit=True, limit_since=T0 - 1790)
    assert _ticks(limited, 60.0) == 1, "at a limit 15m+ turning 30m+"
    # A moved clock key is only a reason to look: with Capacity switched off, a reading the
    # snapshot still carries going old changes nothing drawn ("Capacity is off" either way).
    off = normalize_settings({**SETTINGS_DEFAULTS, "capacity_enabled": False})
    assert _ticks(_session(100, status="", since=T0 - 10), 60.0,
                  capacity=_cap(sampled_at=T0), settings=off) == 0, "an unseen age flip republished"  # fmt: skip


def test_ten_thousand_sessions_coming_and_going_leave_nothing_behind() -> None:
    """Every cache keyed by a session grows with churn unless it is pruned to the live set
    (safety row 11). The model keeps none; this proves it, and that the room is exactly
    the live sessions after ten thousand have come and gone."""
    latest: list[Any] = []
    worker, _ = _worker()
    worker._publish_cb = lambda snap: latest.__setitem__(slice(None), [snap])  # keep only the last
    worker._spend_index = control.SpendToday(day=local_day_key(time.time()), by_session={})

    def sizes() -> dict[str, int]:
        out = {}
        for owner, prefix in ((vars(worker), "worker."), (vars(control), "control.")):
            for name, value in owner.items():
                if isinstance(value, (dict, list, set, tuple, frozenset)) and not name.startswith("__"):
                    out[prefix + name] = len(value)
        return out

    def lines_alive() -> int:
        gc.collect()
        return sum(1 for obj in gc.get_objects() if isinstance(obj, control.SessionLine))

    live = tuple(_session(pid) for pid in (1, 2, 3))
    worker._snapshot = replace(worker._snapshot, sessions=live)
    worker._publish(worker._snapshot)
    before = sizes()
    # Counted before the churn: another module loaded in this process (pytest imports them
    # all) may hold session lines of its own, which are no business of this worker's.
    alive_before = lines_alive()
    for batch in range(100):
        churn = tuple(_session(10_000 + batch * 100 + n) for n in range(100))
        worker._capacity_read_at = time.time()
        worker._snapshot = replace(worker._snapshot, sessions=churn, capacity=_cap(*(_load(r, 500 * MIB) for r in churn)))
        worker._publish(worker._snapshot)
        worker._control_tick()
    worker._snapshot = replace(worker._snapshot, sessions=live, capacity=None)
    worker._publish(worker._snapshot)
    assert [line.pid for line in latest[0].control.sessions] == [1, 2, 3], latest[0].control.sessions
    grown = {name: (before.get(name), size) for name, size in sizes().items() if size > before.get(name, 0)}
    assert not grown, grown
    alive = lines_alive()
    assert alive == alive_before, f"{alive} session lines alive after the churn, {alive_before} before"


def test_a_change_of_the_answer_is_one_log_line_and_names_nobody() -> None:
    """The log says what the bar answered and when: one line per change of the verdict or
    its reasons, none while it stays the same, and nothing of a session in it."""
    rows = (_session(100, cwd=f"/clients/{CANARY}/orbit", name=f"orbit-{CANARY}"),)
    worker, _published = _worker(sessions=rows, capacity=_cap(_load(rows[0], 900 * MIB)))
    worker._capacity_read_at = time.time()
    lines, saved = _capture_log()
    try:
        for _ in range(4):
            worker._publish(worker._snapshot)
        first = [text for text in lines if text.startswith("control: start another ")]
        assert len(first) == 1, lines
        worker._publish(replace(worker._snapshot, capacity=None))  # the machine is no longer read (setting on)
        worker._publish(worker._snapshot)
        said = [text for text in lines if text.startswith("control: start another ")]
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert len(said) == 2 and said[0] != said[1], lines
    assert "machine_unknown" in said[1] and said[1].endswith("· 1 session, 0 helpers"), said
    assert all(CANARY not in text and rows[0].session_id not in text for text in lines), lines


def test_a_build_that_raises_is_one_log_line_and_nothing_private() -> None:
    """A model that cannot be built must not stop the publish it rides on, and its log
    line names the exception's type only: a message can carry a folder or an argv."""
    rows = (_session(100, cwd=f"/clients/{CANARY}/orbit", name="orbit-7c"),)
    worker, published = _worker(sessions=rows)
    worker._publish(worker._snapshot)
    good = published[-1].control
    lines, saved = _capture_log()
    real = control.build

    def boom(*_a: Any, **_k: Any) -> Any:
        raise ValueError(f"cannot read /clients/{CANARY}/orbit")

    control.build = boom  # type: ignore[assignment]
    try:
        for _ in range(3):
            worker._publish(worker._snapshot)
    finally:
        control.build = real  # type: ignore[assignment]
        app_mod._log = saved  # type: ignore[assignment]
    assert good is not None and len(published) == 4, "the publish went on"
    assert all(snap.control is None for snap in published[1:]), "a room that could not be built is not shown"
    assert lines == ["control room build failed: ValueError"], lines
    # And a working build logs nothing at all about a session.
    lines, saved = _capture_log()
    try:
        worker._publish(replace(worker._snapshot, capacity=_cap(_load(rows[0], GIB))))
        worker._control_tick()
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert not any(CANARY in line or rows[0].session_id in line for line in lines), lines


def test_a_failing_build_publishes_no_room_and_the_tick_stays_quiet() -> None:
    """The old room is not kept: its rows stop being true, and every surface says the
    sessions could not be read while the build fails. Nor may a failing build make the
    loop publish on every wake: with no room there is nothing to tick. The next publish
    that happens anyway builds again, and a build that works brings the room back."""
    clock = [T0]
    rows = (_session(100, status="waiting", since=T0 - 10),)
    worker, published = _worker(sessions=rows)
    worker._control_clock_fn = lambda: clock[0]
    worker._publish(worker._snapshot)
    assert published[-1].control is not None
    lines, saved = _capture_log()
    real = control.build
    builds = [0]

    def boom(*_a: Any, **_k: Any) -> Any:
        builds[0] += 1
        raise OSError("unreadable")

    control.build = boom  # type: ignore[assignment]
    try:
        # Other jobs keep publishing while the build fails: each carries no room.
        for n in range(5):
            clock[0] = T0 + 60 * n
            worker._publish(worker._snapshot)
        assert len(published) == 6 and all(snap.control is None for snap in published[1:]), published
        count = len(published)
        # The loop wakes again and again across every duration step: not one publish.
        for n in range(400):
            clock[0] = T0 + 300 + 10 * n
            assert worker._control_tick() is False
        assert len(published) == count, f"{len(published) - count} publishes from a failing build"
        assert builds[0] == 5, f"the tick built {builds[0] - 5} times with nothing to tick"
    finally:
        control.build = real  # type: ignore[assignment]
        app_mod._log = saved  # type: ignore[assignment]
    assert lines == ["control room build failed: OSError"], lines
    # The next publish builds again: the room is back, and the tick works again.
    worker._publish(worker._snapshot)
    back = published[-1].control
    assert back is not None and [line.pid for line in back.sessions] == [100], back
    assert worker._control_clock is not None

    # A build that first fails on a tick says so once (no room), then the tick is quiet.
    worker, published = _worker(sessions=rows)
    clock[0] = T0
    worker._control_clock_fn = lambda: clock[0]
    worker._publish(worker._snapshot)
    count = len(published)
    lines, saved = _capture_log()
    control.build = boom  # type: ignore[assignment]
    try:
        for n in range(200):
            clock[0] = T0 + 290 + 10 * n  # waiting 5m+ from the first tick on
            worker._control_tick()
    finally:
        control.build = real  # type: ignore[assignment]
        app_mod._log = saved  # type: ignore[assignment]
    assert len(published) == count + 1 and published[-1].control is None, published[count:]
    assert lines == ["control room build failed: OSError"], lines


def test_the_quota_gate_counts_with_the_titles_own_helpers() -> None:
    """The quota half is the default login's binding window and the title's room count,
    never a sum across accounts; a noted slot is not room and shows no figure."""
    worker, _ = _worker()
    gate = worker._quota_gate(worker._snapshot)
    assert gate == control.QuotaGate(default_alias="main", default_has_room=True, rooms=(1, 2), autoswitch=False,
                                     window="5h", pct=42.0, next_reset=""), gate  # fmt: skip
    full = (
        replace(_accounts()[0], five_hour_pct=97.0, five_hour_resets_at="23:15"),
        _accounts()[1],
    )
    worker, _ = _worker(accounts=full, autoswitch_enabled=True)
    worker._control_clock_fn = lambda: time.mktime((2026, 12, 4, 22, 0, 0, 0, 0, -1))
    gate = worker._quota_gate(worker._snapshot)
    assert (gate.default_has_room, gate.rooms, gate.autoswitch, gate.window, gate.pct) == (False, (0, 2), True, "5h", 97.0), gate
    assert gate.next_reset == "23:15", gate  # at 22:00 on the worker's own clock
    worker, _ = _worker(account_notes={1: "re-login needed"})
    gate = worker._quota_gate(worker._snapshot)
    assert (gate.default_has_room, gate.window, gate.pct) == (False, "", None), gate
    worker, _ = _worker(accounts=())
    assert worker._quota_gate(worker._snapshot) == control.QuotaGate(), "nothing known is unknown, not full"


def _local(hour: int, minute: int) -> float:
    return time.mktime((2026, 12, 4, hour, minute, 0, 0, 0, -1))


def test_the_gates_next_reset_is_the_titles_on_the_workers_clock() -> None:
    """The sentence's ``next HH:MM`` and the title's ``· next HH:MM`` are one loop, read
    on the worker's injected clock: with two full accounts resetting at 00:00 and 23:15,
    at 22:00 the next is 23:15 and at 23:30 it is 00:00 (through midnight). A reset that
    is not a plain HH:MM (a dated one) is no candidate, in the gate as in the title."""
    def accounts(first: str, second: str) -> tuple[AccountRow, ...]:
        return (
            replace(_accounts()[0], five_hour_pct=97.0, five_hour_resets_at=first),
            replace(_accounts()[1], five_hour_pct=95.0, five_hour_resets_at=second),
        )

    shim = type("Shim", (), {"_title_threshold": staticmethod(app_mod.CCUsageWidgetApp._title_threshold)})()
    cases = (
        (("23:15", "00:00"), (22, 0), "23:15"),
        (("23:15", "00:00"), (23, 30), "00:00"),
        (("00:00", "23:15"), (22, 0), "23:15"),
        (("Dec 5 14:50", "23:15"), (23, 30), "23:15"),
        (("Dec 5 14:50", "Dec 5 09:00"), (22, 0), ""),
    )
    for resets, (hour, minute), want in cases:
        worker, published = _worker(accounts=accounts(*resets))
        worker._control_clock_fn = lambda h=hour, m=minute: _local(h, m)
        gate = worker._quota_gate(worker._snapshot)
        assert gate.next_reset == want, (resets, hour, minute, gate)
        # The title, at the same minute, prints the same reset.
        title = app_mod.CCUsageWidgetApp._title_fleet(shim, worker._snapshot, now_minutes=hour * 60 + minute)
        assert title == ("0/2 · next " + want if want else "0/2"), (resets, hour, minute, title)
        # And the sentence the room carries says it (the room is built on the same clock).
        worker._publish(worker._snapshot)
        sentence = published[-1].control.start.sentence
        assert (("· next " + want) in sentence) if want else ("next" not in sentence), sentence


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
