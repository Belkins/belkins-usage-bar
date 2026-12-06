"""Capacity on the worker: the job, its commands, its notifications and the self-restart.

``SPEC-CAPACITY.md`` sections 4.2, 4.9, 4.11 and 4.12 are the design. What each
test defends, and why it matters to the person in front of the menu:

===  ===================================================================  ==============================================================
 1   the job joins the fleet rows the accounts job just wrote              :func:`test_the_job_runs_after_the_accounts_job_and_sees_its_rows`
 2   figures ride with the next publish, alarms go at once (trap 2.8)      :func:`test_figures_ride_with_the_next_publish_and_alarms_go_at_once`
 3   switched off, Capacity reads nothing and draws nothing                :func:`test_off_reads_nothing_and_clears_the_field`
 4   a raising monitor is one log line and no hot loop, and no argv        :func:`test_a_raising_monitor_is_logged_once_and_never_leaves_the_deadline_in_the_past`
 5   the capacity deadline wakes the loop by itself                        :func:`test_the_capacity_deadline_is_in_the_min_of_deadlines`
 6   Refresh, the capacity command and the capacity wake force a pass      :func:`test_refresh_commands_and_the_capacity_wake_force_a_pass`
 7   the settings switch re-arms or clears                                 :func:`test_set_setting_rearms_or_clears`
 8   an hour of a Mac under steady pressure notifies nothing (trap 2.10)   :func:`test_an_hour_of_calm_or_steady_pressure_sends_nothing`
 9   entering critical is one notification, staying there is none          :func:`test_entering_critical_sends_once_and_staying_sends_no_second`
10   one notification per runaway identity, pid AND start time             :func:`test_a_runaway_sends_once_per_identity`
11   the soft states notify only with their flag                           :func:`test_soft_states_send_only_with_the_flag`
12   a failed pass neither sends nor releases                              :func:`test_a_failed_pass_neither_sends_nor_releases`
13   the two switches gate every capacity notification                     :func:`test_capacity_notifications_obey_both_switches`
14   a cap trip ends in exit status 75, after the normal shutdown          :func:`test_a_cap_trip_ends_in_exit_status_75`
15   a normal quit and a SIGTERM still exit as they did                    :func:`test_a_normal_quit_and_a_sigterm_exit_as_before`
16   launchd's record of the previous exit, read once, failing closed      :func:`test_the_loop_guard_reads_launchd_for_the_previous_exit`
17   a trip that can never restart is one standing line, no exit           :func:`test_a_trip_that_can_never_restart_raises_one_standing_line`
18   at most one self-restart in six hours of uptime                       :func:`test_the_panel_restarts_itself_at_most_once_in_six_hours`
19   the app's own wiring carries the loop guard to the worker             :func:`test_the_real_wiring_carries_the_loop_guard_to_the_worker`
20   a person's quit and a self-restart keep their own exit status         :func:`test_a_persons_quit_and_a_self_restart_do_not_take_each_others_exit_status`
21   the standing line goes when the panel is under its cap again          :func:`test_the_standing_line_goes_when_the_panel_is_under_its_cap_again`
22   a big leftover is one notification per identity (SPEC 12.8)           :func:`test_a_big_leftover_sends_once_per_identity`
23   ...under both switches, held by a failed pass, released when gone     :func:`test_big_leftover_notifications_obey_both_switches_and_a_failed_pass`
===  ===================================================================  ==============================================================

No test here reads another live process or signals one. The monitors are
fakes that return hand-built :class:`~cc_usage_widget.capacity.CapacitySnapshot`
objects; ``launchctl`` is a fake runner with a canned answer; the exit is an
injected list append. Names are synthetic (``orbit-7c``, ``/work/orbit``).

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_capacity_worker.py
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
# Every state file this module could reach goes to a throwaway home, never the checkout's.
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="cap-worker-test-"))

from cc_usage_widget import __main__ as main_mod  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget.capacity import (  # noqa: E402
    CapacitySnapshot,
    Leftover,
    Machine,
    Runaway,
    ToolGroup,
)
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402

GIB = 1024**3
MIB = 1024**2
CANARY = "CAPACITY_CANARY_9W4_do_not_leak"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _settings(**over: Any) -> dict[str, Any]:
    return normalize_settings({**SETTINGS_DEFAULTS, **over})


def _machine(**over: Any) -> Machine:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB,
        wanted=40 * GIB,
        available=7 * GIB,
        swap_used=18 * GIB,
        swap_total=20 * GIB,
        pressure="normal",
        ncpu=18,
        thermal="nominal",
    )
    base.update(over)
    return Machine(**base)


def _cap(**over: Any) -> CapacitySnapshot:
    base: dict[str, Any] = dict(
        sampled_at=1000.0,
        ok=True,
        machine=_machine(),
        headroom=6,
        state="calm",
        states=(),
        reason="",
        tools=(ToolGroup(key="antigravity", label="Antigravity", footprint=3 * GIB),),
    )
    base.update(over)
    return CapacitySnapshot(**base)


class _Monitor:
    """A CapacityMonitor stand-in: hands back the scripted snapshot, records what it was given."""

    def __init__(self, *snaps: Any, error: BaseException | None = None) -> None:
        self.snaps = list(snaps)
        self.error = error
        self.calls: list[tuple[tuple[Any, ...], bool]] = []

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        self.calls.append((tuple(sessions), bool(force)))
        if self.error is not None:
            raise self.error
        if len(self.snaps) > 1:
            return self.snaps.pop(0)
        return self.snaps[0] if self.snaps else None


def _worker(monitor: Any = None, *, settings: dict[str, Any] | None = None, **snap_over: Any) -> tuple[Any, list[Any]]:
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=settings or _settings(), **snap_over),
        sources=(),
        capacity=monitor,
    )
    return worker, published


def _row(pid: int, name: str) -> SimpleNamespace:
    return SimpleNamespace(pid=pid, name=name, status="busy", cwd="/work/orbit")


def _loop_once_bounded(worker: Any, next_ui: float, next_cost: float, *, within: float = 2.0) -> tuple[Any, ...]:
    """``_loop_once`` with a stop command queued after *within* seconds.

    The capacity job runs only when its own deadline wakes the loop. If that deadline ever
    drops out of the loop's min() the wait would last until the far-off ``next_ui`` (an
    hour); the stop turns that into a quick, readable failure (``stop`` comes back True)."""
    stopper = threading.Timer(within, lambda: worker.submit("__stop__", None))
    stopper.daemon = True
    stopper.start()
    try:
        return worker._loop_once(next_ui, next_cost)
    finally:
        stopper.cancel()


def _capture_log() -> tuple[list[str], Any]:
    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    return lines, saved


# ---------------------------------------------------------------------------
# 1-5: the job
# ---------------------------------------------------------------------------


def test_the_job_runs_after_the_accounts_job_and_sees_its_rows() -> None:
    """SPEC 4.2: the engine never looks for sessions a second time; it weighs the fleet rows
    the accounts job put in the snapshot. Run before that job, it would weigh last minute's
    fleet, and a session started this tick would be missing from its own Mac's figures."""
    snap = _cap()
    monitor = _Monitor(snap)
    worker, published = _worker(monitor)
    order: list[str] = []

    def accounts_job(*, force: bool = False, **_kw: Any) -> None:
        order.append("accounts")
        worker._publish(replace(worker._snapshot, sessions=(_row(4242, "orbit-7c"),)))

    worker._run_accounts_job = accounts_job  # type: ignore[assignment]
    real_run = worker._run_capacity_job

    def capacity_job(*, force: bool = False) -> None:
        order.append("capacity")
        real_run(force=force)

    worker._run_capacity_job = capacity_job  # type: ignore[assignment]
    worker._next_capacity = 0.0
    far = time.monotonic() + 3600
    stop, *_ = worker._loop_once(0.0, far)
    assert stop is False
    assert order == ["accounts", "capacity"], order
    assert monitor.calls, "the capacity job did not run on a due tick"
    sessions, force = monitor.calls[0]
    assert [getattr(s, "name", None) for s in sessions] == ["orbit-7c"], sessions
    assert force is False
    assert published[-1].capacity is snap
    # Re-armed by the interval (10 s default), not left due.
    assert worker._next_capacity >= time.monotonic() + 9, worker._next_capacity - time.monotonic()


def test_figures_ride_with_the_next_publish_and_alarms_go_at_once() -> None:
    """Trap 2.8: every publish rebuilds the whole menu, and this panel's remaining leak grows in
    step with rebuilds. On a working Mac some figure moves on nearly every ten-second pass, so
    publishing each change would rebuild the menu six times a minute. The rule: the first reading
    goes out at once; a pass that changed only figures publishes nothing and its figures are
    drawn by the next publish, whichever job makes it; a change of state, an alarm or a lost
    reading goes out at once; and figures nobody has drawn for five minutes (300 s) are published."""
    first, figures = _cap(headroom=6), _cap(headroom=4)
    critical = _cap(headroom=4, state="critical", states=("critical",))
    alarm = replace(critical, runaways=(Runaway(pid=7, start_us=7, label="node vitest", owner="orbit-7c", rule="fast"),))
    lost = replace(alarm, ok=False, stale=True, notes=("the process table could not be read",))
    worker, published = _worker(_Monitor(first, first, first, figures, figures, critical, alarm, lost, lost))
    worker._run_capacity_job()
    assert len(published) == 1 and published[-1].capacity is first, "the first reading must show at once"
    worker._run_capacity_job()
    worker._run_capacity_job()
    assert len(published) == 1, f"an unchanged pass was published again ({len(published)} publishes)"
    worker._run_capacity_job()
    assert len(published) == 1, "a change of figures alone rebuilt the menu"
    assert worker._snapshot.capacity is figures, "the new figures were dropped instead of stored"
    worker._publish(replace(worker._snapshot, wiring_errors=("another job published",)))
    assert len(published) == 2 and published[-1].capacity is figures, "the next publish did not carry the figures"
    worker._run_capacity_job()
    assert len(published) == 2
    worker._run_capacity_job()
    assert len(published) == 3 and published[-1].capacity is critical, "a change of state waited"
    worker._run_capacity_job()
    assert len(published) == 4 and published[-1].capacity is alarm, "a new alarm waited"
    worker._run_capacity_job()
    assert len(published) == 5 and published[-1].capacity is lost, "a lost reading waited"
    worker._run_capacity_job()
    assert len(published) == 5

    # The ceiling: figures nobody has drawn for 300 s are published, a second earlier they are not.
    resampled = replace(figures, sampled_at=2000.0)  # a new object that would draw exactly the same
    quiet, drawn = _worker(_Monitor(first, figures, figures, figures, resampled))
    quiet._run_capacity_job()
    quiet._run_capacity_job()
    assert len(drawn) == 1 and quiet._snapshot.capacity is figures
    quiet._capacity_drawn_at = time.monotonic() - 290.0
    quiet._run_capacity_job()
    assert len(drawn) == 1, "figures were published before five minutes had passed"
    quiet._capacity_drawn_at = time.monotonic() - 300.0
    quiet._run_capacity_job()
    assert len(drawn) == 2 and drawn[-1].capacity is figures, "old figures were never published"
    quiet._capacity_drawn_at = time.monotonic() - 900.0
    quiet._run_capacity_job()
    assert quiet._snapshot.capacity is resampled and len(drawn) == 2, "figures already on the screen were published again"

    # A pass somebody asked for (Refresh now, the capacity wake) shows its figures at once.
    asked, shown = _worker(_Monitor(first, figures))
    asked._run_capacity_job()
    asked._run_capacity_job(force=True)
    assert len(shown) == 2 and shown[-1].capacity is figures, "a forced pass waited for another job"


def test_a_leftover_that_asks_for_attention_is_drawn_at_once_and_a_listed_one_is_not() -> None:
    """The same rule for leftovers (SPEC 12.2). One that asks for attention (proven, likely,
    big) is an alarm: the pass that finds it publishes at once, and so does every turn of its
    stop (stopping, still running, gone), or the Stop a person is looking for would wait up to
    five minutes behind the figures. A merely listed one (detached, small) is a row in the full
    list: finding it, or losing it, rebuilds nothing by itself and rides with the next publish."""
    from cc_usage_widget.capacity import Leftover

    calm = _cap(headroom=6)
    listed = Leftover(pid=40, start_us=40, label="node", klass="listed", evidence="detached, 3 h", footprint=60 * MIB)
    proven = Leftover(pid=41, start_us=41, label="node vitest", klass="proven",
                      evidence="left by orbit-7c, which ended 14:02", footprint=3 * GIB, procs=4)
    with_listed = replace(calm, leftovers=(listed,))
    with_proven = replace(calm, leftovers=(proven, listed))
    stopping = replace(calm, leftovers=(replace(proven, stop_state="stopping"), listed))
    still = replace(calm, leftovers=(replace(proven, stop_state="still_running"), listed))
    gone = replace(calm, leftovers=(listed,))
    worker, published = _worker(_Monitor(calm, with_listed, with_proven, stopping, still, gone, calm))
    worker._run_capacity_job()
    assert len(published) == 1
    worker._run_capacity_job()
    assert len(published) == 1, "a listed leftover rebuilt the menu by itself"
    assert worker._snapshot.capacity is with_listed, "the listed leftover was dropped instead of stored"
    for step, what in ((with_proven, "a proven leftover waited"), (stopping, "the turn to stopping waited"),
                       (still, "the turn to still running waited"), (gone, "its end waited")):
        before = len(published)
        worker._run_capacity_job()
        assert len(published) == before + 1 and published[-1].capacity is step, what
    worker._run_capacity_job()
    assert len(published) == 5, "losing a listed leftover rebuilt the menu by itself"


def test_off_reads_nothing_and_clears_the_field() -> None:
    """capacity_enabled off: no monitor is built, no table is read, and a figure already on
    screen goes away, by whichever path the setting changed (here: a snapshot that already
    carries the off setting, as a disk reload would leave it)."""
    old = _cap()
    monitor = _Monitor(_cap())
    worker, published = _worker(monitor, settings=_settings(capacity_enabled=False), capacity=old)
    assert worker._capacity_due_at(time.monotonic()) == 0.0, "a stale figure must make the job due once"
    worker._run_capacity_job(force=True)
    assert monitor.calls == [], "Capacity read the process table while switched off"
    assert published and published[-1].capacity is None
    assert worker._capacity_due_at(time.monotonic()) == float("inf")
    # Off with no monitor yet: the lazy build must not happen either.
    built: list[int] = []
    lazy, _published = _worker(None, settings=_settings(capacity_enabled=False))
    lazy._capacity_auto_wire = True
    lazy._build_capacity_monitor = lambda: built.append(1) or _Monitor(_cap())  # type: ignore[assignment]
    lazy._run_capacity_job(force=True)
    assert built == [], "a monitor was built while Capacity is off"


def test_a_raising_monitor_is_logged_once_and_never_leaves_the_deadline_in_the_past() -> None:
    """A job must never kill the worker or hot-loop it. A monitor that raises on every pass is
    one log line per failing streak (10 s pace: 8,640 a day otherwise), its deadline moves on,
    and the line carries the exception's type and frame - never its message, which here holds
    an argv-like secret (trap 2.9)."""
    monitor = _Monitor(error=RuntimeError(f"bad argv --token={CANARY}"))
    worker, published = _worker(monitor)
    lines, saved = _capture_log()
    try:
        far = time.monotonic() + 3600
        for _ in range(3):
            worker._next_capacity = 0.0
            stop, _ui, _cost, _eng = _loop_once_bounded(worker, far, far)
            assert stop is False, "the loop slept past the capacity deadline"
            assert worker._next_capacity > time.monotonic(), "a raising monitor left the deadline in the past"
        assert len(monitor.calls) == 3, monitor.calls
        failures = [line for line in lines if "capacity refresh failed" in line]
        assert len(failures) == 1, lines
        assert "RuntimeError" in failures[0], failures
        assert CANARY not in "\n".join(lines), "an exception message reached the log"
        assert not published, "a failed pass published something"
        # Recovery is said once, and a later failure is loud again.
        monitor.error = None
        monitor.snaps = [_cap()]
        worker._run_capacity_job()
        monitor.error = KeyError("x")
        worker._run_capacity_job()
        assert sum("capacity refresh failed" in line for line in lines) == 2, lines
    finally:
        app_mod._log = saved  # type: ignore[assignment]


def test_the_capacity_deadline_is_in_the_min_of_deadlines() -> None:
    """With every other deadline far off, the capacity deadline alone must wake the loop: a
    job whose deadline is not in the min() runs only when something else happens to wake it."""
    snap = _cap()
    monitor = _Monitor(snap)
    worker, published = _worker(monitor)
    worker._next_capacity = time.monotonic() + 0.3
    started = time.monotonic()
    later = time.monotonic() + 3600.0
    stop, *_ = _loop_once_bounded(worker, later, later, within=3.0)
    elapsed = time.monotonic() - started
    assert stop is False and monitor.calls, "the loop slept past the capacity deadline"
    assert elapsed < 2.0, elapsed
    assert published[-1].capacity is snap


# ---------------------------------------------------------------------------
# 6-7: commands, wakes, settings
# ---------------------------------------------------------------------------


def test_refresh_commands_and_the_capacity_wake_force_a_pass() -> None:
    """"Refresh now" and a ``bswap`` wake with the capacity scope each run one FORCED pass now
    (force skips the 60 s publish floor). A wake for another scope does not. The capacity-only
    refresh command is gone (SPEC-CAPACITY 19.5: nothing sent it), and is ignored as unknown."""
    monitor = _Monitor(_cap())
    worker, _published = _worker(monitor)
    worker._capacity_auto_wire = True
    worker._run_accounts_job = lambda **_kw: None  # type: ignore[assignment]
    worker._run_update_check_job = lambda **_kw: None  # type: ignore[assignment]
    worker._force_sources_due = lambda: None  # type: ignore[assignment]
    worker._collect_quota_rows = lambda: ()  # type: ignore[assignment]

    assert not hasattr(app_mod, "_CMD_REFRESH_CAPACITY")
    worker._handle_command(("refresh_capacity", None))
    assert monitor.calls == [], "the deleted capacity-only command still runs a pass"
    worker._handle_command((app_mod._CMD_REFRESH, None))
    assert [force for _s, force in monitor.calls] == [True], monitor.calls
    worker._handle_command((app_mod._CMD_EXTERNAL_WAKE, ("capacity",)))
    assert [force for _s, force in monitor.calls] == [True, True], monitor.calls
    worker._handle_command((app_mod._CMD_EXTERNAL_WAKE, ("update",)))
    assert len(monitor.calls) == 2, "a wake for another scope ran a capacity pass"
    assert worker._next_capacity > time.monotonic() + 5, "a forced pass did not re-arm the pace"


def test_set_setting_rearms_or_clears() -> None:
    """Off clears the field and stops the job; on runs a pass at once; a shorter pace takes
    effect now rather than after the old, longer one."""
    snap = _cap()
    monitor = _Monitor(snap)
    worker, published = _worker(monitor, capacity=snap)
    worker._capacity_auto_wire = True

    worker._handle_command((app_mod._CMD_SET_SETTING, ("capacity_enabled", False)))
    assert published[-1].capacity is None, "switching Capacity off left its figures on screen"
    assert worker._capacity_due_at(time.monotonic()) == float("inf")
    assert monitor.calls == []

    worker._handle_command((app_mod._CMD_SET_SETTING, ("capacity_enabled", True)))
    assert [force for _s, force in monitor.calls] == [True], monitor.calls
    assert published[-1].capacity is snap

    worker._next_capacity = time.monotonic() + 1000.0
    worker._handle_command((app_mod._CMD_SET_SETTING, ("capacity_interval_seconds", 5)))
    left = worker._next_capacity - time.monotonic()
    assert left <= 5.5, f"a shorter pace waited out the old deadline ({left:.0f} s left)"


# ---------------------------------------------------------------------------
# 8-13: notifications
# ---------------------------------------------------------------------------


class _Mac:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    def send(self, event: Any) -> bool:
        self.sent.append(event)
        return True


def _notifier(clock: list[float]) -> tuple[Any, _Mac]:
    mac = _Mac()
    home = Path(tempfile.mkdtemp(prefix="cap-notify-"))
    notifier = notify_mod.Notifier(
        settings=lambda: {**SETTINGS_DEFAULTS, "notifications_enabled": True, "telegram_notifications_enabled": False},
        ledger_path=home / "notify_state.json",
        credentials_path=home / "notify.json",
        mac_sender=mac,
        clock=lambda: clock[0],
        dispatch=lambda work: work(),
    )
    return notifier, mac


def _drive(snaps: list[Any], *, step: float = 10.0) -> list[str]:
    """Publish *snaps* in order through one notifier; return the keys it sent."""
    clock = [1_000_000.0]
    notifier, mac = _notifier(clock)
    previous = None
    for snap in snaps:
        notifier.notify(previous, snap)
        previous = snap
        clock[0] += step
    return [event.key for event in mac.sent if event.key.startswith("capacity:")]


def _ui(cap: Any, **settings: Any) -> Any:
    return app_mod.UiSnapshot(settings=_settings(**settings), capacity=cap)


def test_an_hour_of_calm_or_steady_pressure_sends_nothing() -> None:
    """Trap 2.10 / SPEC 4.12: the evidence Mac sat at pressure "warning" with 24 GB of flat swap
    and a load of two to three times its cores all day. An hour of that, sampled every 10 s,
    must send nothing; neither must an hour of "few left" with the soft states at their default."""
    steady = _cap(machine=_machine(pressure="warning", swap_used=24 * GIB, load5=40.0), reason="24.0 GB already in swap")
    calm = _cap()
    few = _cap(headroom=1, state="few_left", states=("few_left",), reason="+1 · 18.0 GB already in swap")
    hour = [_ui(calm if i % 2 else steady) for i in range(360)] + [_ui(few) for _ in range(360)]
    assert _drive(hour) == []


def test_entering_critical_sends_once_and_staying_sends_no_second() -> None:
    """Entering the critical state is one crit notification; an hour inside it is no second
    one. Leaving and entering again (a new episode) notifies again."""
    calm = _ui(_cap())
    crit = _ui(_cap(state="critical", states=("critical",), headroom=0, reason="memory pressure is critical"))
    sent = _drive([calm] + [crit] * 360)
    assert sent == ["capacity:critical"], sent
    clock = [1_000_000.0]
    notifier, mac = _notifier(clock)
    notifier.notify(None, crit)
    event = mac.sent[-1]
    assert event.severity == notify_mod.SEVERITY_CRIT and event.scope == notify_mod.SCOPE_CAPACITY, event
    assert "memory pressure is critical" in event.text and "Antigravity 3.0 GB" in event.text, event.text
    episodes = _drive([calm, crit, crit] + [calm] * 12 + [crit])
    assert episodes == ["capacity:critical", "capacity:critical"], episodes


def test_a_runaway_sends_once_per_identity() -> None:
    """A runaway key is the pid AND its start time (trap 2.2): the same process staying a
    runaway is one notification; a new process that reuses the pid is a new one."""
    def runaway(start_us: int) -> Any:
        return Runaway(pid=4242, start_us=start_us, label="node vitest", owner="orbit-7c", rule="fast",
                       footprint=int(4.5 * GIB), growth_mb_min=1500.0, cpu_pct=98.0)

    first = _ui(_cap(runaways=(runaway(1_000_001),)))
    reused = _ui(_cap(runaways=(runaway(2_000_002),)))
    sent = _drive([_ui(_cap())] + [first] * 30 + [reused] * 30)
    assert sent == ["capacity:runaway:4242:1000001", "capacity:runaway:4242:2000002"], sent
    clock = [1_000_000.0]
    notifier, mac = _notifier(clock)
    notifier.notify(None, first)
    assert mac.sent[-1].subtitle == "node vitest (orbit-7c) at 4.5 GB", mac.sent[-1].subtitle
    # Listed five minutes after its climb, it may have stopped growing: the words say what happened.
    assert mac.sent[-1].message == "grew fast and is still running, 1500 MB/min, 98% CPU", mac.sent[-1].message


def test_soft_states_send_only_with_the_flag() -> None:
    """few left, swapping, heat and cpu notify only with capacity_notify_soft_states on."""
    soft = _cap(state="swapping", states=("swapping", "heat", "cpu", "few_left"), headroom=1, reason="swap grew 1.2 GB in 10 min")
    assert _drive([_ui(_cap()), _ui(soft), _ui(soft)]) == []
    on = _drive([_ui(_cap(), capacity_notify_soft_states=True)] + [_ui(soft, capacity_notify_soft_states=True)] * 3)
    assert sorted(on) == [
        "capacity:state:cpu",
        "capacity:state:few_left",
        "capacity:state:heat",
        "capacity:state:swapping",
    ], on


def test_a_failed_pass_neither_sends_nor_releases() -> None:
    """A pass that could not read the table (ok=False) says nothing about memory. It must not
    send - even carrying an old critical state - and must not release the held key either, or
    the next good pass announces a critical state the person has already been told about."""
    crit = _ui(_cap(state="critical", states=("critical",), headroom=0))
    failed = _ui(CapacitySnapshot(sampled_at=1.0, ok=False, state="critical", states=("critical",), stale=True,
                                  notes=("the process table could not be read",)))
    absent = _ui(None)
    assert _drive([failed] * 5) == [], "a failed pass sent a notification"
    sent = _drive([crit] + [failed] * 30 + [absent] * 30 + [crit] * 5)
    assert sent == ["capacity:critical"], sent
    assert notify_mod.SCOPE_CAPACITY not in notify_mod.observed_scopes(failed)
    assert notify_mod.SCOPE_CAPACITY not in notify_mod.observed_scopes(absent)
    assert notify_mod.SCOPE_CAPACITY in notify_mod.observed_scopes(crit)


def test_capacity_notifications_obey_both_switches() -> None:
    """capacity_notifications_enabled off silences them; capacity_enabled off too (its field is
    cleared by the worker, but a stale field must still not speak). The self check's key exists."""
    crit = _cap(state="critical", states=("critical",), headroom=0)
    assert _drive([_ui(_cap(), capacity_notifications_enabled=False), _ui(crit, capacity_notifications_enabled=False)]) == []
    assert _drive([_ui(_cap(), capacity_enabled=False), _ui(crit, capacity_enabled=False)]) == []
    over = _cap(self_over_cap=True, self_footprint=1300 * MIB)
    assert _drive([_ui(_cap()), _ui(over), _ui(over)]) == ["capacity:self"]
    # The words must hold whether or not a restart follows (outside launchd, or held, it does not).
    told = notify_mod._capacity_conditions(_ui(over))["capacity:self"]
    assert "once" not in told.message and "if it cannot, its menu says why" in told.message, told.message


def _left(pid: int, start_us: int, klass: str, mb: int, **over: Any) -> Leftover:
    base: dict[str, Any] = dict(pid=pid, start_us=start_us, label="node vitest", klass=klass,
                                evidence="its session ended 14:02", footprint=mb * MIB, procs=3,
                                heavy=mb >= 1024)
    base.update(over)
    return Leftover(**base)


def test_a_big_leftover_sends_once_per_identity() -> None:
    """SPEC 12.8: a leftover that asks for attention (proven, likely or big) and holds 1 GB or
    more is one notification per identity, pid AND start time, for as long as it stands. The
    words are the label, the size and the evidence, and say the menu can stop it: never an argv
    or a path. A listed one (only the full list shows it) and a small one say nothing."""
    big = _left(4242, 1_000_001, "proven", 1536)
    first = _ui(_cap(leftovers=(big,)))
    reused = _ui(_cap(leftovers=(replace(big, start_us=2_000_002),)))
    sent = _drive([_ui(_cap())] + [first] * 30 + [reused] * 30)
    assert sent == ["capacity:big:4242:1000001", "capacity:big:4242:2000002"], sent
    for klass in ("proven", "likely", "big"):
        assert _drive([_ui(_cap(leftovers=(_left(7, 7, klass, 1024),)))]) == ["capacity:big:7:7"], klass
    quiet = [
        _left(7, 7, "listed", 4096),  # listed: the full list only
        _left(8, 8, "proven", 1023),  # a megabyte under the floor
        _left(9, 9, "likely", 600),
    ]
    assert _drive([_ui(_cap(leftovers=tuple(quiet)))] * 5) == [], "a listed or small leftover notified"
    clock = [1_000_000.0]
    notifier, mac = _notifier(clock)
    secret = _left(4242, 1_000_001, "likely", 1536, label="node server.js", evidence="folder deleted")
    notifier.notify(None, _ui(_cap(leftovers=(secret,))))
    event = mac.sent[-1]
    assert event.scope == notify_mod.SCOPE_CAPACITY and event.severity == notify_mod.SEVERITY_WARN, event
    assert event.subtitle == "node server.js holds 1.5 GB", event.subtitle
    assert event.message == "folder deleted; the menu can stop it", event.message
    assert "/" not in event.text, event.text


def test_a_tree_at_the_one_gigabyte_line_notifies_once() -> None:
    """The notification keys on the engine's held line (``Leftover.heavy``), not on the bare
    1 GB: a proven tree that swings between 1,050 and 1,000 MB stays one notification, where
    the bare floor released the key a minute after each dip and sent it again on the next
    rise. When the engine lets go of the line (under 90%), the key is released; a later
    crossing is a new entry and says so once."""
    up = _ui(_cap(leftovers=(_left(4242, 1_000_001, "proven", 1050),)))
    dip = _ui(_cap(leftovers=(_left(4242, 1_000_001, "proven", 1000, heavy=True),)))
    swings = [_ui(_cap())] + [up] * 12 + [dip] * 12 + [up] * 12 + [dip] * 12
    assert _drive(swings) == ["capacity:big:4242:1000001"], _drive(swings)
    # The size alone does not decide: 1.5 GB that the engine does not call heavy says nothing.
    assert _drive([_ui(_cap(leftovers=(_left(7, 7, "proven", 1536, heavy=False),)))] * 3) == []
    gone = _ui(_cap(leftovers=(_left(4242, 1_000_001, "proven", 900, heavy=False),)))
    again = [_ui(_cap())] + [up] * 12 + [gone] * 12 + [up] * 12
    assert _drive(again) == ["capacity:big:4242:1000001"] * 2, _drive(again)


def test_big_leftover_notifications_obey_both_switches_and_a_failed_pass() -> None:
    """Gated like its neighbours: capacity_notifications_enabled off or capacity_enabled off
    says nothing. A failed pass (ok False) neither sends nor releases, so the next good pass
    does not announce the same leftover again; one that is gone on a good pass is released, so
    the same identity standing again later (after the 60 s throttle) is told again."""
    big = _ui(_cap(leftovers=(_left(4242, 1_000_001, "big", 2048),)))
    assert _drive([_ui(_cap(leftovers=big.capacity.leftovers), capacity_notifications_enabled=False)] * 3) == []
    assert _drive([_ui(_cap(leftovers=big.capacity.leftovers), capacity_enabled=False)] * 3) == []
    failed = _ui(replace(big.capacity, ok=False, stale=True, notes=("the process table could not be read",)))
    assert _drive([failed] * 5) == [], "a failed pass sent a notification"
    assert _drive([big] + [failed] * 30 + [big] * 3) == ["capacity:big:4242:1000001"]
    assert notify_mod._capacity_conditions(failed) == {}
    gone = _ui(_cap())
    assert _drive([big] + [gone] * 10 + [big]) == ["capacity:big:4242:1000001", "capacity:big:4242:1000001"], \
        "a leftover that went away was never released"


# ---------------------------------------------------------------------------
# 14-17: the self check's restart
# ---------------------------------------------------------------------------


class _QuitRig:
    """Stands in for AppKit's terminate: ``rumps.quit_application`` emits the quit hook the way
    ``applicationWillTerminate_`` does, and the exit is a list, so the test process lives on."""

    def __init__(self, app: Any) -> None:
        self.exits: list[int] = []
        self.quits = 0
        self.hook = main_mod._exit_status_on_quit(app, exit_fn=self.exits.append)
        self._saved = app_mod.rumps.quit_application

        def quit_application(*_a: Any, **_kw: Any) -> None:
            self.quits += 1
            self.hook()

        app_mod.rumps.quit_application = quit_application

    def close(self) -> None:
        app_mod.rumps.quit_application = self._saved


def _app() -> Any:
    app = app_mod.CCUsageWidgetApp(settings=_settings(), sources=())
    app._main_dispatch = lambda work: work()
    return app


def test_a_cap_trip_ends_in_exit_status_75() -> None:
    """SPEC 4.9 / E16: launchd restarts the panel only after a failing exit, and the normal
    quit ends in 0. A published self_over_cap must end, through the normal shutdown, in 75."""
    app = _app()
    rig = _QuitRig(app)
    try:
        over = _cap(self_over_cap=True, self_footprint=1300 * MIB)
        worker = app._worker
        worker._capacity = _Monitor(over)
        app.configure_self_restart(refusal=None)
        app._attach_self_restart()  # the wiring run() itself uses
        lines, saved = _capture_log()
        try:
            worker._run_capacity_job()
        finally:
            app_mod._log = saved  # type: ignore[assignment]
        assert app.snapshot().capacity is over, "the trip snapshot was not published before the restart"
        assert rig.quits == 1, "the trip did not go through the normal shutdown"
        assert rig.exits == [75], rig.exits
        assert main_mod._final_exit_status(app) == 75
        assert any(app_mod.CAPACITY_SELF_CAP_MARKER in line and "1.3 GB" in line for line in lines), lines
        # main() wires the same hook onto rumps' before_quit, where AppKit's terminate emits it.
        import rumps.events as rumps_events

        installed: list[int] = []
        hook = main_mod._install_restart_exit(app, exit_fn=installed.append)
        try:
            assert hook is not None and hook in rumps_events.before_quit.callbacks
            hook()
            assert installed == [75], installed
        finally:
            rumps_events.before_quit.unregister(hook)
        # One request per process: a second over-cap pass asks for nothing more.
        worker._capacity = _Monitor(replace(over, self_footprint=1400 * MIB))
        worker._run_capacity_job()
        assert rig.quits == 1 and rig.exits == [75], (rig.quits, rig.exits)
    finally:
        rig.close()


def test_a_normal_quit_and_a_sigterm_exit_as_before() -> None:
    """The seam must not change any other exit: a Quit and a SIGTERM still end with no status
    of ours (AppKit's own 0), and main's fallback return is 0. A panel built without a launchd
    verdict refuses to restart itself, so a hand-run panel never just disappears."""
    app = _app()
    rig = _QuitRig(app)
    saved_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        app.shutdown()
        assert rig.quits == 1 and rig.exits == [], rig.exits
        assert main_mod._final_exit_status(app) == 0

        app2 = _app()
        rig2 = _QuitRig(app2)
        try:
            main_mod._install_signal_handlers(app2)
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler)
            handler(signal.SIGTERM, None)
            assert rig2.quits == 1 and rig2.exits == [], rig2.exits
            assert main_mod._final_exit_status(app2) == 0
        finally:
            rig2.close()
        assert _app()._self_restart_refusal is not None, "a panel with no launchd verdict may restart itself"
    finally:
        rig.close()
        for sig, handler in saved_handlers.items():
            signal.signal(sig, handler)


def _launchctl(stdout: str, returncode: int = 0, calls: list[list[str]] | None = None) -> Any:
    def runner(argv: Any, **kwargs: Any) -> Any:
        if calls is not None:
            calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), returncode, stdout, "")

    return runner


def _print(code: Any) -> str:
    """A ``launchctl print`` reply shaped like the real one: the job's own ``last exit code``
    first, and a nested dictionary carrying another one after it."""
    return (
        "gui/501/com.cc-usage-widget = {\n"
        "\tactive count = 1\n"
        "\tpath = /work/orbit/com.cc-usage-widget.plist\n"
        "\tstate = running\n"
        f"\tlast exit code = {code}\n"
        "\tspawn type = interactive (4)\n"
        "\tendpoints = {\n"
        "\t\tlast exit code = 0\n"
        "\t}\n"
        "}\n"
    )


def test_the_loop_guard_reads_launchd_for_the_previous_exit() -> None:
    """The loop guard's one fact (SPEC 4.9): did the previous process of this job leave with a
    self-restart? launchd's own record is the state, so there is no file to go stale. It is read
    with an argument list (no shell), only where a restart is possible at all: never outside
    launchd, never in a test. Anything unreadable allows the one restart."""
    env = {"XPC_SERVICE_NAME": "com.cc-usage-widget"}
    calls: list[list[str]] = []
    assert main_mod._restarted_for_cap(env, runner=_launchctl(_print(75), calls=calls)) is True
    assert calls == [["/bin/launchctl", "print", f"gui/{os.getuid()}/com.cc-usage-widget"]], calls
    for code in ("0", "1", "-9", "(never exited)", "1: Operation not permitted", "78: EX_CONFIG"):
        assert main_mod._restarted_for_cap(env, runner=_launchctl(_print(code))) is False, code
    assert main_mod._parse_last_exit_code(_print(75)) == 75
    # launchd's own lines, copied from `launchctl print` on macOS 26 (4 Dec 2026). A non-zero code
    # carries its name: reading only bare digits made a real 75 "unreadable" (held by luck) and
    # made a crash look like a spent restart (held for six hours for nothing).
    assert main_mod._parse_last_exit_code("\tlast exit code = 75: EX_TEMPFAIL\n") == 75
    assert main_mod._parse_last_exit_code("\tlast exit code = 0\n") == 0
    assert main_mod._parse_last_exit_code("\tlast exit code = (never exited)\n") is None
    assert main_mod._parse_last_exit_code(_print("1: Operation not permitted")) == 1
    assert main_mod._restarted_for_cap(env, runner=_launchctl(_print("75: EX_TEMPFAIL"))) is True
    assert main_mod._parse_last_exit_code(_print("(never exited)")) is None, "the real wording of a first run"
    # An answer that cannot be read is NOT "no restart was spent": the guard fails closed. With
    # nothing else recording a spent restart, reading it the other way lets a panel that starts
    # over its cap exit 75 after every start, with nothing to stop it.
    assert main_mod._parse_last_exit_code("garbage") == main_mod.EXIT_UNREADABLE
    assert main_mod._parse_last_exit_code(_print("(some new wording)")) == main_mod.EXIT_UNREADABLE
    assert main_mod._parse_last_exit_code(None) == main_mod.EXIT_UNREADABLE
    assert main_mod._restarted_for_cap(env, runner=_launchctl("garbage")) is True
    assert main_mod._restarted_for_cap(env, runner=_launchctl(_print(75), returncode=113)) is True, "exit 113: launchd does not know the job"
    assert main_mod._restarted_for_cap(env, runner=_launchctl("", returncode=113)) is True

    def broken(*_a: Any, **_kw: Any) -> Any:
        raise OSError("no launchctl")

    assert main_mod._restarted_for_cap(env, runner=broken) is True
    # Where no restart is possible the answer is a refusal, and launchd is not asked at all.
    assert main_mod._self_restart_refusal(env) is None
    untouched: list[list[str]] = []
    assert main_mod._self_restart_refusal({}) == "not started by launchd"
    assert main_mod._self_restart_refusal({**env, "CC_USAGE_WIDGET_NO_REVEAL": "1"}) == "test mode"
    assert main_mod._restarted_for_cap({}, runner=_launchctl(_print(75), calls=untouched)) is False
    assert main_mod._restarted_for_cap(
        {**env, "CC_USAGE_WIDGET_NO_REVEAL": "1"}, runner=_launchctl(_print(75), calls=untouched)
    ) is False
    assert untouched == [], "launchctl was read outside launchd or in test mode"


def test_a_trip_that_can_never_restart_raises_one_standing_line() -> None:
    """With nothing to bring the panel back (not under launchd), a trip must not exit and must
    not be silent: one standing problem line, kept by the rival rescan, with sizes only."""
    over = _cap(self_over_cap=True, self_footprint=1300 * MIB)
    requests: list[int] = []
    worker, published = _worker(_Monitor(over, replace(over, self_footprint=1500 * MIB)))
    worker.attach_self_restart(lambda: requests.append(1), refusal="not started by launchd")
    lines, saved = _capture_log()
    try:
        worker._run_capacity_job()
        worker._run_capacity_job()
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert requests == [], "a refused trip restarted the panel"
    errors = [text for text in worker._snapshot.wiring_errors if app_mod.CAPACITY_SELF_CAP_MARKER in text]
    assert len(errors) == 1, worker._snapshot.wiring_errors
    assert "1.3 GB" in errors[0] and "1024 MB" in errors[0] and "not started by launchd" in errors[0], errors[0]
    assert not re.search(r"/work/|/Users/", errors[0]), errors[0]
    assert sum(app_mod.CAPACITY_SELF_CAP_MARKER in line for line in lines) == 1, lines
    worker._rival_detector = lambda: []
    worker._next_rival_scan = 0.0
    worker._maybe_rescan_rivals(time.monotonic())
    assert any(app_mod.CAPACITY_SELF_CAP_MARKER in text for text in worker._snapshot.wiring_errors)
    # Without a refusal and with a route, the same trip asks for the restart once.
    allowed, _pub = _worker(_Monitor(over))
    allowed.attach_self_restart(lambda: requests.append(2), refusal=None)
    allowed._run_capacity_job()
    allowed._run_capacity_job()
    assert requests == [2], requests


def test_the_panel_restarts_itself_at_most_once_in_six_hours() -> None:
    """The loop guard (SPEC 4.9). A restart that does not cure the leak must not become a loop,
    and a slow leak must not wait for a person: this panel reached 9 GB and 15 GB unwatched, and
    its known leak takes over a day to reach the cap. So a process whose predecessor restarted
    for the cap holds its own trip until it has been up six hours (21,600 s), says so in one
    standing line meanwhile, and then restarts by itself, with nothing new published."""
    over = _cap(self_over_cap=True, self_footprint=1300 * MIB)
    up = [2 * 3600.0]
    requests: list[str] = []
    held, _published = _worker(_Monitor(over))  # the monitor returns the same object from now on
    held.attach_self_restart(lambda: requests.append("held"), after_restart=True, uptime=lambda: up[0])
    lines, saved = _capture_log()
    try:
        held._run_capacity_job()
        held._run_capacity_job()
        assert requests == [], "it restarted two hours after restarting for the same thing"
        errors = [text for text in held._snapshot.wiring_errors if app_mod.CAPACITY_SELF_CAP_MARKER in text]
        assert len(errors) == 1 and "6 hours" in errors[0] and "1.3 GB" in errors[0], held._snapshot.wiring_errors
        up[0] = 21599.0
        held._run_capacity_job()
        assert requests == [], "it restarted a second short of six hours"
        up[0] = 21600.0
        held._run_capacity_job()
        held._run_capacity_job()
        assert requests == ["held"], requests
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert sum("! Capacity" in line for line in lines) == 1, "the standing line was logged on every pass"
    # A process whose predecessor did NOT restart for the cap goes at its first trip, however young.
    fresh, _pub = _worker(_Monitor(over))
    fresh.attach_self_restart(lambda: requests.append("fresh"), after_restart=False, uptime=lambda: 5.0)
    fresh._run_capacity_job()
    assert requests == ["held", "fresh"], requests
    # And the hold never overrides a refusal: outside launchd nothing restarts at any age.
    never, _pub = _worker(_Monitor(over))
    never.attach_self_restart(
        lambda: requests.append("never"), refusal="not started by launchd", after_restart=True, uptime=lambda: 9e9
    )
    never._run_capacity_job()
    assert requests == ["held", "fresh"], requests


def test_the_real_wiring_carries_the_loop_guard_to_the_worker() -> None:
    """The six-hour rule is only as good as the two lines that pass it on: ``__main__`` decides it
    from launchd, the app stores it, ``run()`` hands it to the worker. Driven here through those
    same functions: with a 75 on launchd's record a young process holds its trip and stays up;
    with a 0 it restarts; with an unreadable answer it holds."""
    env = {"XPC_SERVICE_NAME": "com.cc-usage-widget"}
    over = _cap(self_over_cap=True, self_footprint=1300 * MIB)
    for reply, restarts in ((_print(75), 0), (_print(0), 1), ("garbage", 0)):
        app = _app()
        rig = _QuitRig(app)
        try:
            refusal, after = main_mod._configure_self_restart(app, env, runner=_launchctl(reply))
            assert refusal is None and after is (restarts == 0), (reply[:20], refusal, after)
            app._attach_self_restart()
            worker = app._worker
            worker._capacity = _Monitor(over)
            _lines, saved = _capture_log()
            try:
                worker._run_capacity_job()
            finally:
                app_mod._log = saved  # type: ignore[assignment]
            assert rig.quits == restarts, (reply[:20], rig.quits)
            assert rig.exits == [75] * restarts, (reply[:20], rig.exits)
            held = [text for text in worker._snapshot.wiring_errors if app_mod.CAPACITY_SELF_CAP_MARKER in text]
            assert len(held) == (1 - restarts), (reply[:20], worker._snapshot.wiring_errors)
        finally:
            rig.close()
    # Outside launchd nothing is asked and nothing restarts.
    app = _app()
    asked: list[list[str]] = []
    assert main_mod._configure_self_restart(app, {}, runner=_launchctl(_print(0), calls=asked)) == ("not started by launchd", False)
    assert asked == [] and app._self_restart_refusal == "not started by launchd"


def test_a_persons_quit_and_a_self_restart_do_not_take_each_others_exit_status() -> None:
    """Exit status 75 means "launchd, start me again". A person who clicks Quit while a
    self-restart is flushing has asked for the opposite and must get it; a cap trip that arrives
    while a person's quit is in flight must not bring the panel back; and a restart whose
    hand-off to the main thread fails must not leave a 75 behind for the next ordinary Quit."""
    # A person's quit first, then the trip: the quit stays a quit.
    app = _app()
    rig = _QuitRig(app)
    try:
        app.shutdown()
        app.request_self_restart()
        assert app.exit_status() is None and rig.exits == [] and rig.quits == 1, (app.exit_status(), rig.exits, rig.quits)
    finally:
        rig.close()
    # The trip first, then a person's Quit during the flush: the person wins.
    app = _app()
    seen: list[int | None] = []
    saved_quit = app_mod.rumps.quit_application
    app_mod.rumps.quit_application = lambda *_a, **_kw: seen.append(app.exit_status())  # type: ignore[assignment]
    try:
        app.request_self_restart()
        assert seen == [75] and app.exit_status() == 75
        app.shutdown()
        assert app.exit_status() is None, "a Quit clicked during a self-restart still exits 75"
        assert seen == [75], "the second quit ran the shutdown again"
    finally:
        app_mod.rumps.quit_application = saved_quit  # type: ignore[assignment]
    # The hand-off fails: nothing is marked, and a later Quit is an ordinary one.
    app = _app()
    rig = _QuitRig(app)

    def no_main_loop(_work: Any) -> None:
        raise RuntimeError("no main loop")

    app._main_dispatch = no_main_loop
    _lines, saved = _capture_log()
    try:
        app.request_self_restart()
        assert app.exit_status() is None, "a failed hand-off left exit status 75 behind"
        app.shutdown()
        assert rig.exits == [] and main_mod._final_exit_status(app) == 0
    finally:
        app_mod._log = saved  # type: ignore[assignment]
        rig.close()


def test_the_standing_line_goes_when_the_panel_is_under_its_cap_again() -> None:
    """A line that says "over its memory cap" must stop saying it once that is false (the panel
    shrank, or the cap was raised), and must come back if the panel goes over again: a held or
    refused trip latches nothing. A failed pass proves nothing and changes nothing."""
    over = _cap(self_over_cap=True, self_footprint=1300 * MIB)
    under = _cap(self_over_cap=False, self_footprint=900 * MIB)
    # A pass that read nothing, as the engine writes one: every figure at its default, so
    # "not over the cap" here is the absence of a reading, not a reading.
    failed = CapacitySnapshot(sampled_at=1000.0, ok=False, notes=("the process table could not be read",))
    assert failed.self_over_cap is False
    again = _cap(self_over_cap=True, self_footprint=1400 * MIB)
    worker, _published = _worker(_Monitor(over, failed, under, again, again))
    requests: list[int] = []
    worker.attach_self_restart(lambda: requests.append(1), refusal="not started by launchd")

    def lines_now() -> list[str]:
        return [text for text in worker._snapshot.wiring_errors if app_mod.CAPACITY_SELF_CAP_MARKER in text]

    _log_lines, saved = _capture_log()
    try:
        worker._run_capacity_job()
        assert len(lines_now()) == 1 and "1.3 GB" in lines_now()[0]
        worker._run_capacity_job()
        assert len(lines_now()) == 1, "a pass that read nothing removed the line"
        worker._run_capacity_job()
        assert lines_now() == [], "the panel is under its cap and the menu still says it is over"
        worker._run_capacity_job()
        assert len(lines_now()) == 1 and "1.4 GB" in lines_now()[0], "a second trip was not told"
        worker._run_capacity_job()
        assert len(lines_now()) == 1
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert requests == []


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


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
