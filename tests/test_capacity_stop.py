"""Stopping a leftover: :mod:`cc_usage_widget.capacity_stop` and the worker that drives it.

``SPEC-CAPACITY.md`` sections 4.10 and 12.4 are the design: *the guard is the feature*. What
each test defends, and why it matters to the person who clicked Stop:

===  ======================================================================  =====================================================================
 1   every refusal of the fresh verdict is final, with its own sentence      :func:`test_every_refusal_signals_nothing_and_says_why`
 2   Stop asks the root only; it never touches the children                  :func:`test_stop_sends_sigterm_to_the_root_only`
 3   Force stop ends the leaves first and the root last                      :func:`test_force_stop_ends_the_leaves_first_and_the_root_last`
 4   each member's identity is read again right before its own signal        :func:`test_a_member_that_changes_between_the_verdict_and_its_signal_is_skipped`
 5   a broken judge, identity read or killer ends the action, quietly        :func:`test_an_exception_ends_the_action_as_failed_and_names_no_path`
 6   pid 0, 1 and negative numbers are never signalled                       :func:`test_pid_zero_one_and_negative_are_never_signalled`
 7   a test run with no killer signals nothing at all                        :func:`test_a_test_run_with_no_killer_calls_nothing`
 8   a verdict about another process is not a verdict about this one         :func:`test_a_verdict_for_another_identity_is_not_trusted`
 9   the worker: a stop reaches the killer with SIGTERM for the root          :func:`test_the_worker_stops_the_root_it_was_given`
10   the worker: a pid reused since the row was drawn is refused              :func:`test_the_worker_refuses_a_pid_reused_since_the_row_was_drawn`
11   the worker: every never-row code is refused, and the person is told      :func:`test_the_worker_refuses_every_never_row_code_and_tells_once`
12   the worker: force stop order, re-reading each member                     :func:`test_the_worker_force_stops_a_tree_leaves_first`
13   the worker: Stop all goes on past one that is gone                       :func:`test_stop_all_goes_on_past_one_that_is_gone`
14   the worker: two passes, now and after the grace, on an injected clock    :func:`test_a_stop_draws_now_and_again_after_the_grace`
15   the worker: the follow-up pass wakes the real loop by itself             :func:`test_the_follow_up_pass_is_in_the_min_of_deadlines`
16   the worker: Capacity off does nothing                                    :func:`test_capacity_off_judges_and_signals_nothing`
17   the worker: a malformed payload is one log line and nothing else         :func:`test_a_malformed_payload_is_ignored`
18   the worker: a raising judge does not kill the loop or stall a deadline   :func:`test_a_raising_judge_does_not_kill_the_loop`

SAFETY. Nothing here signals a process. Every killer is a recording fake, every pid is an
invented number in a :class:`~cc_usage_widget.procs.StaticTable` or a hand-built verdict, and
the one test that runs with no killer at all replaces ``os.kill`` and the module's own killer
with recorders first, so even a regression in the guard it tests reaches no real process.
Names are synthetic (``orbit-7c``, ``/work/orbit``).

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_capacity_stop.py
"""

from __future__ import annotations

import os
import re
import signal
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="cap-stop-test-"))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import capacity, capacity_stop, procs  # noqa: E402
from cc_usage_widget.capacity import Verdict  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

def _refuse_real_kill(pid: int, sig: int) -> None:
    raise AssertionError(f"a test reached the real killer (pid {pid}, signal {sig})")


# A net under every test here: the module's real killer raises instead of signalling, so even a
# planted bug in the guard against it (or a test that forgot its recorder) cannot reach a process.
capacity_stop._os_kill = _refuse_real_kill  # type: ignore[assignment]

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
TERM, KILL = signal.SIGTERM, signal.SIGKILL
CANARY = "CAPACITY_CANARY_5S1_do_not_leak"
SECRET_PATH = f"/work/orbit/{CANARY}/server.js"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _Killer:
    """Records ``(pid, signal)``; signals nothing. ``raise_on`` maps a pid to what to raise."""

    def __init__(self, trace: list[tuple[str, int]] | None = None, raise_on: dict[int, BaseException] | None = None,
                 on_kill: Callable[[int], None] | None = None) -> None:
        self.sent: list[tuple[int, int]] = []
        self.trace = trace
        self.raise_on = raise_on or {}
        self.on_kill = on_kill

    def __call__(self, pid: int, sig: int) -> None:
        if self.trace is not None:
            self.trace.append(("kill", pid))
        if pid in self.raise_on:
            raise self.raise_on[pid]
        self.sent.append((pid, sig))
        if self.on_kill is not None:
            self.on_kill(pid)


def _yes(pid: int = 700, start: int = 9, members: tuple[tuple[int, int], ...] | None = None) -> Verdict:
    return Verdict(pid, start, stoppable=True, klass="listed", label="node vitest", evidence="detached, 3 h",
                   members=members if members is not None else ((pid, start),))


def _judge(verdict: Verdict) -> Callable[[int, int], Verdict]:
    return lambda _p, _s: verdict


def _no_raise(name: str, call: Callable[[], Any]) -> Any:
    """*call*'s result; an exception that escapes is this test's own assertion failure."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - escaping IS the failure under test
        raise AssertionError(f"{name}: {type(exc).__name__} escaped") from None


# ---------------------------------------------------------------------------
# 1-8: capacity_stop
# ---------------------------------------------------------------------------


def test_every_refusal_signals_nothing_and_says_why() -> None:
    """SPEC 12.3: the fresh verdict is the only permission. Each code of the never row, taken
    at the moment of the action, refuses it with that code and the sentence a person reads for
    it, and nothing is signalled, by Stop or by Force stop."""
    assert len(capacity.REFUSALS) == 14  # 17.5 added origin_unread
    for code in capacity.REFUSALS:
        no = Verdict(700, 9, refusal=code, label="node vitest", members=((700, 9), (701, 9)))
        killer = _Killer()
        for result in (
            capacity_stop.stop(700, 9, judge=_judge(no), killer=killer),
            capacity_stop.force_stop(700, 9, judge=_judge(no), identity=lambda _p: 9, killer=killer),
        ):
            assert (result.outcome, result.refusal) == ("refused", code), (code, result)
            assert result.message == capacity_stop.refusal_sentence(code), (code, result.message)
            assert result.label == "node vitest" and not result.ok and result.signalled == (), result
        assert killer.sent == [], (code, killer.sent)
    # A stoppable verdict at pid 1 is still refused, as pid1, before any killer is reached.
    for low in (1, 0, -4):
        killer = _Killer()
        result = capacity_stop.stop(low, 9, judge=_judge(_yes(low)), killer=killer)
        assert (result.outcome, result.refusal) == ("refused", "pid1") and killer.sent == [], (low, result)


def test_stop_sends_sigterm_to_the_root_only() -> None:
    """Stop asks: SIGTERM, once, to the root. Its children are the root's to end; signalling
    them too would cut a build off mid-write when its parent would have shut it down cleanly."""
    killer = _Killer()
    tree = ((700, 9), (701, 9), (702, 9))
    result = capacity_stop.stop(700, 9, judge=_judge(_yes(members=tree)), killer=killer)
    assert killer.sent == [(700, TERM)], killer.sent
    assert (result.outcome, result.signalled, result.skipped) == ("sent", ((700, 9),), ()), result
    assert result.ok and result.label == "node vitest" and result.message, result


def test_force_stop_ends_the_leaves_first_and_the_root_last() -> None:
    """A three-level tree: 700 has 701 and 703, 701 has 702. ``members`` lists the root first
    and every child after its parent; the kills go in the reverse order, so no parent outlives
    long enough to see a child die and start another in its place. Every signal is SIGKILL."""
    tree = ((700, 9), (701, 9), (703, 9), (702, 9))
    killer = _Killer()
    result = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: 9, killer=killer)
    assert killer.sent == [(702, KILL), (703, KILL), (701, KILL), (700, KILL)], killer.sent
    assert result.outcome == "sent" and result.signalled == ((702, 9), (703, 9), (701, 9), (700, 9)), result
    assert result.skipped == () and result.message == "Force stopped.", result


def test_a_member_that_changes_between_the_verdict_and_its_signal_is_skipped() -> None:
    """Trap 2.2 inside a force stop: the verdict is a moment old by the time the last member's
    turn comes. Here 701 ends the instant 702 is killed and its pid is taken by a stranger.
    The identity must be read right before 701's own signal, not once at the start, so 701 is
    skipped and the root still goes. The trace proves the read sits right before each kill."""
    starts = {700: 9, 701: 9, 702: 9}
    trace: list[tuple[str, int]] = []

    def identity(pid: int) -> int | None:
        trace.append(("identity", pid))
        return starts.get(pid)

    def reuse(pid: int) -> None:
        if pid == 702:
            starts[701] = 777  # a new process now holds 701

    killer = _Killer(trace=trace, on_kill=reuse)
    tree = ((700, 9), (701, 9), (702, 9))
    result = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=identity, killer=killer)
    assert killer.sent == [(702, KILL), (700, KILL)], killer.sent
    assert result.skipped == ((701, 9),) and result.signalled == ((702, 9), (700, 9)), result
    assert trace == [("identity", 702), ("kill", 702), ("identity", 701), ("identity", 700), ("kill", 700)], trace
    # One that ended (no process at all) is skipped the same way.
    gone = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)),
                                    identity=lambda p: None if p == 701 else 9, killer=_Killer())
    assert gone.skipped == ((701, 9),) and gone.outcome == "sent", gone
    # Nothing left to signal at all is not "sent".
    none = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: None, killer=_Killer())
    assert none.outcome == "failed" and none.signalled == () and len(none.skipped) == 3, none


def test_an_exception_ends_the_action_as_failed_and_names_no_path() -> None:
    """The worker calls these on its only thread: an exception that escaped would end every
    later pass. Any exception from the judge, the identity read or the killer ends the action
    as ``failed`` and nothing further is signalled for it. A killer's ``OSError`` is the system
    saying no for that one process (it ended, or is not ours): that member is skipped and the
    rest go on. The exception's text, which can hold a path or an argv, is never in the result."""
    tree = ((700, 9), (701, 9), (702, 9))
    boom = RuntimeError(f"cannot read {SECRET_PATH} --token={CANARY}")

    def judge_raises(_p: int, _s: int) -> Verdict:
        raise boom

    def identity_raises_on_701(pid: int) -> int:
        if pid == 701:
            raise boom
        return 9

    cases: dict[str, Callable[[_Killer], capacity_stop.StopResult]] = {
        "stop, judge raises": lambda k: capacity_stop.stop(700, 9, judge=judge_raises, killer=k),
        "stop, judge raises OSError": lambda k: capacity_stop.stop(
            700, 9, judge=lambda _p, _s: (_ for _ in ()).throw(PermissionError(1, SECRET_PATH)), killer=k),
        "force, judge raises": lambda k: capacity_stop.force_stop(700, 9, judge=judge_raises, identity=lambda _p: 9, killer=k),
    }
    for name, run in cases.items():
        killer = _Killer()
        result = _no_raise(name, lambda: run(killer))
        assert result.outcome == "failed" and killer.sent == [], (name, result, killer.sent)
        assert CANARY not in repr(result), (name, result)

    killer = _Killer()
    result = _no_raise("identity raises", lambda: capacity_stop.force_stop(
        700, 9, judge=_judge(_yes(members=tree)), identity=identity_raises_on_701, killer=killer))
    assert result.outcome == "failed" and killer.sent == [(702, KILL)], (result, killer.sent)
    assert result.signalled == ((702, 9),) and CANARY not in repr(result), result

    killer = _Killer(raise_on={701: boom})
    result = _no_raise("force, killer raises", lambda: capacity_stop.force_stop(
        700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: 9, killer=killer))
    assert result.outcome == "failed" and killer.sent == [(702, KILL)], (result, killer.sent)
    assert (700, KILL) not in killer.sent, "a broken killer went on signalling"
    assert CANARY not in repr(result), result

    killer = _Killer(raise_on={700: boom})
    result = _no_raise("stop, killer raises", lambda: capacity_stop.stop(700, 9, judge=_judge(_yes()), killer=killer))
    assert result.outcome == "failed" and CANARY not in repr(result), result

    # The system refusing ONE member is not a broken killer: skip it, go on.
    killer = _Killer(raise_on={701: ProcessLookupError(3, "No such process")})
    result = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: 9, killer=killer)
    assert result.outcome == "sent" and killer.sent == [(702, KILL), (700, KILL)], (result, killer.sent)
    assert result.skipped == ((701, 9),), result
    killer = _Killer(raise_on={700: PermissionError(1, "Operation not permitted")})
    result = capacity_stop.stop(700, 9, judge=_judge(_yes()), killer=killer)
    assert result.outcome == "failed" and result.message and "Operation" not in result.message, result


def test_pid_zero_one_and_negative_are_never_signalled() -> None:
    """``kill(0)`` signals this process's whole group, ``kill(-n)`` group n, ``kill(1)`` launchd.
    None of them may leave, whatever a verdict says, as the root or as a member."""
    for low in (1, 0, -1, -700):
        killer = _Killer()
        stoppable = _yes(low, members=((low, 9),))
        assert not capacity_stop.stop(low, 9, judge=_judge(stoppable), killer=killer).ok
        assert not capacity_stop.force_stop(low, 9, judge=_judge(stoppable), identity=lambda _p: 9, killer=killer).ok
        assert killer.sent == [], (low, killer.sent)
        # As a member of an ordinary root's tree: skipped, and the real members still go.
        killer = _Killer()
        tree = ((700, 9), (low, 9), (701, 9))
        result = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: 9, killer=killer)
        assert killer.sent == [(701, KILL), (700, KILL)], (low, killer.sent)
        assert (low, 9) in result.skipped and result.outcome == "sent", (low, result)
    # The single choke point refuses on its own too.
    for low in (1, 0, -1):
        try:
            capacity_stop._send(_Killer(), low, TERM)
        except OSError:
            pass
        else:
            raise AssertionError(f"_send let pid {low} through")


def test_a_test_run_with_no_killer_calls_nothing() -> None:
    """SPEC 4.10: a fixture's pids are invented numbers a real process on this Mac may hold.
    With no killer given and ``CC_USAGE_WIDGET_NO_REVEAL`` set, the outcome is ``suppressed``
    and NOTHING is called. ``os.kill`` and the module's own killer are replaced by recorders
    for this test, so a broken guard shows up here as a recorded call, not as a dead process."""
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL"), "this module must run under CC_USAGE_WIDGET_NO_REVEAL"
    calls: list[tuple[int, int]] = []
    saved_os_kill, saved_module_kill = os.kill, capacity_stop._os_kill
    os.kill = lambda pid, sig: calls.append((pid, sig))  # type: ignore[assignment]
    capacity_stop._os_kill = lambda pid, sig: calls.append((pid, sig))  # type: ignore[assignment]
    try:
        tree = ((700, 9), (701, 9))
        quiet = capacity_stop.stop(700, 9, judge=_judge(_yes(members=tree)))
        forced = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: 9)
    finally:
        os.kill = saved_os_kill  # type: ignore[assignment]
        capacity_stop._os_kill = saved_module_kill  # type: ignore[assignment]
    assert calls == [], f"a test run signalled {calls}"
    assert quiet.outcome == forced.outcome == "suppressed" and not quiet.ok and not forced.ok, (quiet, forced)
    assert not hasattr(capacity_stop, "default_killer") and not hasattr(capacity_stop, "os_kill")


def test_a_verdict_for_another_identity_is_not_trusted() -> None:
    """A judge that answers about another pid or another start time says nothing about the
    process the person chose. So does a tree that does not start at that root."""
    for verdict in (_yes(701, 9), _yes(700, 8)):
        killer = _Killer()
        assert capacity_stop.stop(700, 9, judge=_judge(verdict), killer=killer).outcome == "failed", verdict
        result = capacity_stop.force_stop(700, 9, judge=_judge(verdict), identity=lambda _p: 9, killer=killer)
        assert result.outcome == "failed" and killer.sent == [], (verdict, result, killer.sent)
    for tree in (((701, 9), (700, 9)), ()):
        killer = _Killer()
        result = capacity_stop.force_stop(700, 9, judge=_judge(_yes(members=tree)), identity=lambda _p: 9, killer=killer)
        assert result.outcome == "failed" and killer.sent == [], (tree, result, killer.sent)
    killer = _Killer()
    assert capacity_stop.stop(700, 9, judge=lambda _p, _s: None, killer=killer).outcome == "failed"  # type: ignore[arg-type,return-value]
    assert killer.sent == []


def test_stop_reads_the_root_again_right_before_its_signal() -> None:
    """The wave-5 second reading (F2): the judge checks the start time and then asks launchd for
    its jobs, which can take up to two seconds, so the pid can pass to another process inside
    the verdict. Stop now reads the root's start through *identity* after the verdict and
    immediately before SIGTERM, with no other call between the two, and refuses as ``changed``
    (another start, or a bool where a number belongs), ``gone`` (no process), or ``failed``
    (the read raised). The verdict alone never sends."""
    trace: list[tuple[str, int]] = []

    def judge(p: int, s: int) -> Verdict:
        trace.append(("judge", p))
        return _yes(p, s)

    def reading(answer: Any) -> Callable[[int], Any]:
        def identity(p: int) -> Any:
            trace.append(("identity", p))
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return identity

    killer = _Killer(trace)
    sent = capacity_stop.stop(700, 9, judge=judge, identity=reading(9), killer=killer)
    assert sent.ok and killer.sent == [(700, TERM)], sent
    assert trace == [("judge", 700), ("identity", 700), ("kill", 700)], trace
    for answer, outcome, code in ((10, "refused", "changed"), (True, "refused", "changed"),
                                  (None, "refused", "gone"), (OSError("x"), "failed", "")):
        del trace[:]
        killer = _Killer(trace)
        result = _no_raise(repr(answer), lambda a=answer, k=killer: capacity_stop.stop(
            700, 9, judge=judge, identity=reading(a), killer=k))
        assert (result.outcome, result.refusal, killer.sent) == (outcome, code, []), (answer, result)
        assert ("kill", 700) not in trace, (answer, trace)
    assert capacity_stop.stop(700, 9, judge=judge, identity=reading(10), killer=_Killer()).message == (
        "That process number now belongs to another process, so nothing was stopped.")
    # True equals 1 in Python: a start of 1 answered with a bool is still no start time.
    killer = _Killer()
    result = capacity_stop.stop(700, 1, judge=judge, identity=reading(True), killer=killer)
    assert (result.outcome, result.refusal, killer.sent) == ("refused", "changed", []), result


def test_a_pid_reused_while_the_engine_judged_is_never_sent_a_stop() -> None:
    """The second reader's case on the real engine: a launchd-parented ``node`` whose origin
    could not be read, so the judge asks launchd; while it does, the pid passes to another
    process (start 111 becomes 222). Through the engine's own bound judge, with no identity
    handed over (how the panel and ``bswap capacity stop`` call it), and with the engine's
    ``identity`` handed over, Stop refuses as ``changed`` and the recorder sees no signal."""
    for hand_over in (False, True):
        table = StaticTable({700: _p(1, 300, ("node", "/work/orbit/server.js"), start_us=111, env=None)}, _host())

        def jobs(t: StaticTable = table) -> frozenset[int]:
            t._procs[700]["start_us"] = 222  # noqa: SLF001 - the pid passes to another process
            return frozenset()

        engine = capacity.CapacityEngine(table, clock=lambda: START / 1e6 + 7200, self_pid=99999,
                                         folder_stat=lambda _p: None, sleep=lambda _s: None, launchd_jobs=jobs)
        assert engine.judge(700, 111).stoppable, "the verdict itself passes: the start changed after its check"
        table._procs[700]["start_us"] = 111  # noqa: SLF001
        seen: list[tuple[int, int]] = []
        killer = _Killer(on_kill=lambda p, t=table: seen.append((p, int(t._procs[p]["start_us"]))))  # noqa: SLF001
        extra = {"identity": engine.identity} if hand_over else {}
        result = capacity_stop.stop(700, 111, judge=engine.judge, killer=killer, **extra)
        assert (result.outcome, result.refusal, killer.sent, seen) == ("refused", "changed", [], []), (
            hand_over, result, seen)


# ---------------------------------------------------------------------------
# 9-18: the worker
# ---------------------------------------------------------------------------


def _host() -> HostSample:
    return HostSample(
        ram_total=48 * GIB, free=4 * GIB, purgeable=1 * GIB, inactive=12 * GIB, file_backed=6 * GIB,
        compressor_occupied=2 * GIB, compressor_stored=6 * GIB, swap_used=1 * GIB, swap_total=4 * GIB,
        pressure=procs.PRESSURE_NORMAL, load1=2.0, load5=2.0, load15=2.0, ncpu=18,
        cpu_idle_ticks=700, cpu_total_ticks=1000, thermal="nominal", disk_free=600 * GIB, disk_total=1800 * GIB,
    )


NODE = "/opt/node/bin/node"
START = 1_796_000_000_000_000  # an invented start time, in microseconds


def _p(ppid: int, mb: int, argv: tuple[str, ...], path: str = NODE, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(ppid=ppid, uid=UID, ruid=UID, start_us=START + ppid, footprint=mb * MIB,
                               argv=argv, path=path, cwd="/work/orbit", env={"XPC_SERVICE_NAME": "0"})
    row.update(over)
    return row


def _table() -> StaticTable:
    """A session seat (100), and leftovers: 700 a tree three levels deep (701, 703 under it,
    702 under 701), 710 a lone one. All invented pids in a synthetic table."""
    return StaticTable(
        {
            100: _p(50, 500, ("claude",), "/opt/claude/versions/9.9.9", comm="9.9.9", env={}),
            700: _p(1, 300, ("node", "/work/orbit/node_modules/.bin/vitest"), start_us=START + 700),
            701: _p(700, 200, ("node", "/work/orbit/worker.js"), start_us=START + 701),
            703: _p(700, 100, ("node", "/work/orbit/worker.js"), start_us=START + 703),
            702: _p(701, 50, ("node", "/work/orbit/child.js"), start_us=START + 702),
            710: _p(1, 80, ("node", "/work/orbit/server.js"), start_us=START + 710),
        },
        _host(),
    )


def _settings(**over: Any) -> dict[str, Any]:
    return normalize_settings({**SETTINGS_DEFAULTS, **over})


class _Rig:
    """A worker over a StaticTable-backed CapacityMonitor, with a wall clock for the engine, a
    monotonic clock for the worker's two passes, and a recording killer."""

    def __init__(self, table: StaticTable | None = None, *, settings: dict[str, Any] | None = None) -> None:
        self.table = table or _table()
        self.wall = [5_000.0]
        self.mono = [1_000.0]
        self.monitor = capacity.CapacityMonitor(settings=lambda: _settings(), table=self.table, clock=lambda: self.wall[0])
        self.monitor._engine._self_pid = 900  # type: ignore[union-attr]  # an invented pid: no real process is "the panel"
        self.published: list[Any] = []
        self.worker = app_mod.BackgroundWorker(
            publish=self.published.append,
            snapshot=app_mod.UiSnapshot(settings=settings or _settings()),
            sources=(),
            capacity=self.monitor,
        )
        self.worker._capacity_monotonic = lambda: self.mono[0]
        self.killer = _Killer()
        self.worker._capacity_killer = self.killer
        self.lines: list[str] = []
        self._saved_log = app_mod._log
        app_mod._log = lambda message: self.lines.append(str(message))  # type: ignore[assignment]

    def close(self) -> None:
        app_mod._log = self._saved_log  # type: ignore[assignment]

    def draw(self) -> Any:
        """The pass that drew the rows the person clicked."""
        self.worker._run_capacity_job(force=True)
        return self.worker._snapshot.capacity

    def row(self, pid: int) -> Any:
        cap = self.worker._snapshot.capacity
        return next((left for left in cap.leftovers if left.pid == pid), None)

    def command(self, name: str, payload: Any) -> None:
        self.worker._handle_command((name, payload))

    def advance(self, seconds: float) -> None:
        self.wall[0] += seconds
        self.mono[0] += seconds

    def told(self) -> list[str]:
        return [t for t in self.worker._snapshot.wiring_errors if t.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]


def _rig(*args: Any, **kwargs: Any) -> _Rig:
    return _Rig(*args, **kwargs)


def _no_secret(rig: _Rig) -> None:
    text = "\n".join(rig.lines) + "\n".join(rig.worker._snapshot.wiring_errors)
    assert "/work/" not in text and "node_modules" not in text and CANARY not in text, text


def test_the_worker_stops_the_root_it_was_given() -> None:
    """A Stop the person confirmed reaches the killer as SIGTERM for exactly the root (not its
    three children), the engine is told, and the row reads "stopping" at once."""
    rig = _rig()
    try:
        rig.draw()
        assert rig.row(700) is not None and rig.row(700).procs == 4, rig.worker._snapshot.capacity.leftovers
        before = len(rig.published)
        rig.command(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        assert rig.killer.sent == [(700, TERM)], rig.killer.sent
        assert len(rig.published) == before + 1, "a sent stop must draw once, at once"
        assert rig.row(700).stop_state == capacity.STOP_STATE_STOPPING, rig.row(700)
        assert rig.told() == [], "a sent stop must say nothing more than its row"
        stop_lines = [line for line in rig.lines if line.startswith("capacity stop:")]
        # The evidence is the engine's own phrase for the row the person saw: an interactive
        # origin reads "detached, <age>" (SPEC 12.2), and this fixture's process is seconds old.
        assert stop_lines == ["capacity stop: node vitest [detached, 0 min] sent"], rig.lines
        _no_secret(rig)
    finally:
        rig.close()


def test_the_worker_refuses_a_pid_reused_since_the_row_was_drawn() -> None:
    """Trap 2.2: the row was drawn for (700, its start). Between the draw and the click the
    process ended and another took pid 700. The command carries the identity, the fresh verdict
    says "changed", nothing is signalled, and the person is told once, by the label they saw."""
    rig = _rig()
    try:
        rig.draw()
        rig.table._procs[700]["start_us"] = START + 99_999  # a new process holds 700 now
        rig.command(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        assert rig.killer.sent == [], rig.killer.sent
        told = rig.told()
        assert told == [f"Could not stop node vitest: {capacity_stop.refusal_sentence('changed')}"], told
        rig.command(app_mod._CMD_CAPACITY_FORCE_STOP, (700, START + 700))
        assert rig.killer.sent == [], rig.killer.sent
        assert sum(line.endswith("refused (changed)") for line in rig.lines) == 2, rig.lines
        _no_secret(rig)
    finally:
        rig.close()


class _ScriptedMonitor:
    """A monitor whose judge answers with a scripted refusal: the codes the baseline engine
    cannot produce yet still must be refused through the worker path."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.judged: list[tuple[int, int]] = []
        self.noted: list[tuple[int, int]] = []

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        return capacity.CapacitySnapshot(sampled_at=1.0, leftovers=(
            capacity.Leftover(pid=700, start_us=9, label="node vitest", klass="listed", evidence="detached"),))

    def judge(self, pid: int, start_us: int) -> Verdict:
        self.judged.append((pid, start_us))
        return Verdict(pid, start_us, refusal=self.code, label="node vitest", members=((pid, start_us),))

    def identity(self, _pid: int) -> int:
        return 9

    def note_stop(self, pid: int, start_us: int) -> None:
        self.noted.append((pid, start_us))


def test_the_worker_refuses_every_never_row_code_and_tells_once() -> None:
    """SPEC 12.3 through the worker. The codes the engine produces from a synthetic table today
    (gone, changed, not_mine, pid1, panel, has_parent, launchd_job, terminal, not_dev_tool), and
    every code through a scripted judge. Each: nothing signalled, no note_stop, one line in the
    problem lines with the label and the code's sentence, and a second stop replaces it."""
    table = _table()
    extra = {
        1: _p(0, 10, ("node", "x.js")),
        800: _p(1, 10, ("node", "/work/orbit/a.js"), uid=UID + 1, ruid=UID + 1),
        900: _p(1, 10, ("node", "/work/orbit/panel.js")),
        810: _p(700, 10, ("node", "/work/orbit/b.js")),
        820: _p(1, 10, ("node", "/work/orbit/c.js"), env={"XPC_SERVICE_NAME": "com.example.orbit"}),
        830: _p(1, 10, ("node", "/work/orbit/d.js"), tdev=0x1000004),
        840: _p(1, 10, ("/usr/bin/vim",), "/usr/bin/vim"),
    }
    for pid, row in extra.items():
        table._procs[pid] = row
    rig = _rig(table)
    try:
        rig.draw()
        aims = {
            "gone": (4242, START),
            "changed": (710, START + 1),
            "not_mine": (800, START + 1),
            "pid1": (1, START + 0),
            "panel": (900, START + 1),
            "has_parent": (810, START + 700),
            "launchd_job": (820, START + 1),
            "terminal": (830, START + 1),
            "not_dev_tool": (840, START + 1),
        }
        for code, ident in aims.items():
            assert rig.monitor.judge(*ident).refusal == code, (code, rig.monitor.judge(*ident))
            rig.command(app_mod._CMD_CAPACITY_STOP, (ident,))
            assert rig.killer.sent == [], (code, rig.killer.sent)
            told = rig.told()
            assert len(told) == 1 and told[0].endswith(capacity_stop.refusal_sentence(code)), (code, told)
            assert any(line.endswith(f"refused ({code})") for line in rig.lines), (code, rig.lines[-3:])
        assert all(left.stop_state == "" for left in rig.worker._snapshot.capacity.leftovers), "a refused stop was noted"
        _no_secret(rig)
    finally:
        rig.close()

    for code in capacity.REFUSALS:
        monitor = _ScriptedMonitor(code)
        published: list[Any] = []
        worker = app_mod.BackgroundWorker(publish=published.append, snapshot=app_mod.UiSnapshot(settings=_settings()),
                                          sources=(), capacity=monitor)
        killer = _Killer()
        worker._capacity_killer = killer
        lines: list[str] = []
        saved = app_mod._log
        app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
        try:
            worker._run_capacity_job(force=True)
            worker._handle_command((app_mod._CMD_CAPACITY_STOP, ((700, 9),)))
            worker._handle_command((app_mod._CMD_CAPACITY_FORCE_STOP, (700, 9)))
        finally:
            app_mod._log = saved  # type: ignore[assignment]
        assert monitor.judged == [(700, 9), (700, 9)] and killer.sent == [] and monitor.noted == [], (code, killer.sent)
        told = [t for t in worker._snapshot.wiring_errors if t.startswith("Could not stop")]
        assert told == [f"Could not stop node vitest: {capacity_stop.refusal_sentence(code)}"], (code, told)


def test_the_worker_force_stops_a_tree_leaves_first() -> None:
    """Force stop through the worker: SIGKILL to the tree of the FRESH verdict, every child
    before its parent and the root last. 701 ends and its pid is reused the moment 702 is
    killed: the worker's identity read (the monitor's) sees it, 701 is skipped, the root goes."""
    rig = _rig()
    try:
        rig.draw()
        # A child that appeared after the row was drawn is in the fresh tree: it is killed too.
        rig.table._procs[704] = _p(703, 10, ("node", "/work/orbit/late.js"), start_us=START + 704)

        def reuse(pid: int) -> None:
            if pid == 702:
                rig.table._procs[701]["start_us"] = START + 55_555

        rig.killer.on_kill = reuse
        rig.command(app_mod._CMD_CAPACITY_FORCE_STOP, (700, START + 700))
        pids = [pid for pid, _sig in rig.killer.sent]
        assert all(sig == KILL for _pid, sig in rig.killer.sent), rig.killer.sent
        assert pids[-1] == 700 and 701 not in pids and set(pids) == {700, 702, 703, 704}, pids
        parent = {701: 700, 703: 700, 702: 701, 704: 703}
        for child, up in parent.items():
            if child in pids and up in pids:
                assert pids.index(child) < pids.index(up), (child, up, pids)
        assert rig.told() == [], rig.told()
        assert rig.row(700) is None or rig.row(700).stop_state == "", "a force stop is not a 'stopping' row"
        assert any(line.startswith("capacity force stop: node vitest") and "sent, 4 ended, 1 skipped" in line
                   for line in rig.lines), rig.lines
        _no_secret(rig)
    finally:
        rig.close()


def test_stop_all_goes_on_past_one_that_is_gone() -> None:
    """"Stop all" is the same command with several identities (SPEC 12.4). One that ended
    between the draw and the click is refused as gone and told; the others are still stopped."""
    rig = _rig()
    try:
        rig.draw()
        del rig.table._procs[710]
        rig.command(app_mod._CMD_CAPACITY_STOP, ((710, START + 710), (700, START + 700), (700, START + 700)))
        assert rig.killer.sent == [(700, TERM)], rig.killer.sent
        told = rig.told()
        assert told == [f"Could not stop node server.js: {capacity_stop.refusal_sentence('gone')}"], told
        # The next stop's outcome replaces the line: nothing is said twice.
        rig.command(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        assert rig.told() == [], rig.told()
    finally:
        rig.close()


def test_a_stop_draws_now_and_again_after_the_grace() -> None:
    """SPEC 12.4: the row reads "stopping…" at once and, when the five seconds are over, either
    goes or reads "still running" with Force stop. The regular pass would not draw that: a
    listed row is in neither key the worker publishes on, and the interval is 10 s away. So a
    stop draws twice, both FORCED: once now, and once just after 5 s, on the loop's own deadline."""
    rig = _rig()
    try:
        rig.draw()
        rig.command(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        assert rig.row(700).stop_state == "stopping"
        due = rig.worker._capacity_due_at(rig.mono[0])
        assert 1005.0 < due <= 1006.0, due - 1000.0
        assert rig.worker._next_capacity == 1010.0, rig.worker._next_capacity
        before = len(rig.published)
        rig.advance(4.9)
        assert rig.worker._capacity_tick(rig.mono[0]) is False and len(rig.published) == before
        rig.advance(due - rig.mono[0])
        assert rig.worker._capacity_tick(rig.mono[0]) is True
        assert len(rig.published) == before + 1, "the pass after the grace was not published"
        assert rig.row(700).stop_state == "still_running", rig.row(700)
        assert rig.worker._capacity_follow_up_at is None
        assert rig.worker._capacity_due_at(rig.mono[0]) == rig.mono[0] + 10.0, "the regular pace did not resume"
        # Ended in the grace: the second pass draws it gone.
        rig2 = _rig()
        try:
            rig2.draw()
            rig2.command(app_mod._CMD_CAPACITY_STOP, ((710, START + 710),))
            del rig2.table._procs[710]
            rig2.advance(rig2.worker._capacity_due_at(rig2.mono[0]) - rig2.mono[0])
            assert rig2.worker._capacity_tick(rig2.mono[0]) is True
            assert rig2.row(710) is None and rig2.published[-1].capacity is rig2.worker._snapshot.capacity
        finally:
            rig2.close()
    finally:
        rig.close()


class _CountingMonitor:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        self.calls.append(bool(force))
        return capacity.CapacitySnapshot(sampled_at=float(len(self.calls)))


def _loop_once_bounded(worker: Any, within: float = 2.0) -> tuple[Any, ...]:
    stopper = threading.Timer(within, lambda: worker.submit("__stop__", None))
    stopper.daemon = True
    stopper.start()
    try:
        far = time.monotonic() + 3600.0
        return worker._loop_once(far, far)
    finally:
        stopper.cancel()


def test_the_follow_up_pass_is_in_the_min_of_deadlines() -> None:
    """The second pass needs no thread and no sleep: its deadline is in the loop's min(), so
    the loop wakes for it with every other deadline an hour away, and runs it forced."""
    monitor = _CountingMonitor()
    worker = app_mod.BackgroundWorker(publish=lambda _s: None, snapshot=app_mod.UiSnapshot(settings=_settings()),
                                      sources=(), capacity=monitor)
    worker._next_capacity = time.monotonic() + 3600.0
    worker._capacity_follow_up_at = time.monotonic() + 0.3
    started = time.monotonic()
    stop, *_ = _loop_once_bounded(worker, within=3.0)
    assert stop is False and monitor.calls == [True], monitor.calls
    assert time.monotonic() - started < 2.0
    assert worker._capacity_follow_up_at is None and worker._next_capacity > time.monotonic() + 5


def test_capacity_off_judges_and_signals_nothing() -> None:
    """With Capacity switched off the panel reads no process, so it has no fresh verdict to
    act on: a stop command queued before the switch does nothing at all."""
    rig = _rig(settings=_settings(capacity_enabled=False))
    try:
        judged: list[Any] = []
        real = rig.monitor.judge
        rig.monitor.judge = lambda *a: judged.append(a) or real(*a)  # type: ignore[method-assign]
        rig.command(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        rig.command(app_mod._CMD_CAPACITY_FORCE_STOP, (700, START + 700))
        assert judged == [] and rig.killer.sent == [] and rig.published == [], (judged, rig.killer.sent)
        assert rig.worker._capacity_follow_up_at is None
    finally:
        rig.close()


def test_a_malformed_payload_is_ignored() -> None:
    """A command whose payload is not the promised shape is one short log line and nothing
    else: no judge, no signal, no pass. Shapes: a pid alone, a list, strings, zero and negative
    numbers, a bool for a pid, an empty Stop all, a Stop all handed to Force stop."""
    rig = _rig()
    try:
        rig.draw()
        judged: list[Any] = []
        real = rig.monitor.judge
        rig.monitor.judge = lambda *a: judged.append(a) or real(*a)  # type: ignore[method-assign]
        before = len(rig.published)
        stop_bad = [None, (), 700, (700,), [(700, START + 700)], ((700, str(START + 700)),), ((700, 0),),
                    ((-700, START),), ((True, START),), ((700, START + 700, 1),), ((700, START + 700), "x"),
                    ((700, 5.0),)]
        force_bad = [None, 700, (700,), ((700, START + 700),), [700, START + 700], (0, START), (700, -1),
                     (True, START), (700, START, 1), ("700", START)]
        for payload in stop_bad:
            rig.command(app_mod._CMD_CAPACITY_STOP, payload)
        for payload in force_bad:
            rig.command(app_mod._CMD_CAPACITY_FORCE_STOP, payload)
        assert judged == [] and rig.killer.sent == [] and len(rig.published) == before, (judged, rig.killer.sent)
        malformed = [line for line in rig.lines if "malformed" in line]
        assert len(malformed) == len(stop_bad) + len(force_bad), rig.lines
        assert all(len(line) < 80 and str(START) not in line for line in malformed), malformed
        # The well-formed shapes still work.
        rig.command(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        assert rig.killer.sent == [(700, TERM)]
    finally:
        rig.close()


def test_a_raising_judge_does_not_kill_the_loop() -> None:
    """A judge that raises (a table that cannot be read) must not end the worker thread, must
    not leave a deadline in the past (a hot loop), must signal nothing, and must not put the
    exception's text, which can carry a path, in a log line or the menu."""
    rig = _rig()
    try:
        rig.draw()

        def judge(_pid: int, _start: int) -> Verdict:
            raise RuntimeError(f"read failed at {SECRET_PATH}")

        rig.monitor.judge = judge  # type: ignore[method-assign]
        rig.worker._capacity_monotonic = time.monotonic  # the real loop below runs on the real clock
        rig.worker.submit(app_mod._CMD_CAPACITY_STOP, ((700, START + 700),))
        rig.worker.submit(app_mod._CMD_CAPACITY_FORCE_STOP, (700, START + 700))
        for _ in range(2):
            stop, *_ = _loop_once_bounded(rig.worker)
            assert stop is False
        now = time.monotonic()
        assert rig.killer.sent == [], rig.killer.sent
        assert rig.worker._next_capacity > now and rig.worker._capacity_follow_up_at > now, "a deadline was left in the past"
        told = rig.told()
        assert told == ["Could not stop node vitest: The panel could not check it again, so nothing was stopped."], told
        assert rig.worker._snapshot.accounts_error is None, rig.worker._snapshot.accounts_error
        _no_secret(rig)
        # And the told line leaves after five minutes, with no rebuild of its own.
        published = len(rig.published)
        rig.worker._capacity_monotonic = lambda: now + 299.0
        rig.worker._expire_capacity_stop_note(now + 299.0)
        assert rig.told() == told
        rig.worker._expire_capacity_stop_note(now + 301.0)
        assert rig.told() == [] and len(rig.published) == published
    finally:
        rig.close()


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
