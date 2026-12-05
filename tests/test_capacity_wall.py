"""Memory, wave 3 (SPEC-CAPACITY 15.7): the wall, its states and notices, and ``system_big``.

What this module pins, and why each matters:

===  ====================================================================  =============================================
 1   the two counters are read all or nothing; zero or missing is unknown  test_the_wall_counters_are_all_or_nothing
 2   the share is used over limit, never above 1, unknown stays unknown    test_the_share_is_used_over_limit_and_never_guessed
 3   the real table reads both counters each pass (read-only, this Mac)    test_the_live_table_reads_both_counters
 4   90% for 30 s is critical, with a sentence that names the limit        test_at_ninety_percent_the_state_is_critical_with_the_wall_sentence
 5   80% for a minute is the soft wall state; it is not critical           test_from_eighty_percent_the_soft_wall_state_holds
 6   a share moving around 90% raises once and clears once                 test_a_share_around_ninety_does_not_flap
 7   an unread share raises nothing and clears after the clear window      test_an_unread_share_claims_nothing
 8   the wall sits after swapping and before heat                          test_the_wall_comes_after_swapping_and_before_heat
 9   every list and mapping of the states knows the wall                   test_every_reader_of_the_states_knows_the_wall
10   the critical notice carries the wall sentence; the soft one is opt-in test_the_wall_notifies_through_critical_and_the_soft_switch
11   top's rows are parsed in its own format, units and marks included     test_top_rows_parse_with_units_and_marks
12   one top call in 300 s, off the pass, a failure kept once then dropped test_the_top_scan_*
13   the engine lists root's and others' big processes, never the user's   test_the_engine_lists_system_big_without_the_users_own

Fixtures are synthetic (``orbit``, ``/work/orbit``, invented process names in top's real
format). No test signals a process; the one test that reads this Mac only reads two sysctl
counters. Design numbers are literals here, never read from the module under test.

Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_capacity_wall.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, notify, procs  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CLAUDE = "/work/tools/claude/versions/9.9.9"
SETTINGS = {"capacity_reserve_gb": 4, "capacity_notify_left": 2, "capacity_self_cap_mb": 1024}
LIMIT = 1_000_000


def _host(**over: Any) -> HostSample:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB,
        free=0,
        purgeable=0,
        inactive=12 * GIB,
        file_backed=4 * GIB + 6 * 500 * MIB + 100 * MIB,
        compressor_occupied=9 * GIB,
        compressor_stored=57 * GIB,
        swap_used=8 * GIB,
        swap_total=20 * GIB,
        pressure=procs.PRESSURE_NORMAL,
        load1=4.0,
        load5=4.0,
        load15=4.0,
        ncpu=18,
        cpu_idle_ticks=500,
        cpu_total_ticks=1000,
        thermal="nominal",
        disk_free=600 * GIB,
        disk_total=1800 * GIB,
    )
    base.update(over)
    return HostSample(**base)


def _rows() -> dict[int, dict[str, Any]]:
    return {
        100: dict(ppid=50, uid=UID, ruid=UID, start_us=5_000_100, footprint=500 * MIB, resident=250 * MIB,
                  argv=("claude",), path=CLAUDE, cwd="/work/orbit"),
    }


class WallSim:
    """A Mac over time whose only moving part is the compressor's share of its limit
    (``share=None`` takes both counters away). Everything else stays calm."""

    def __init__(self, share: float | None = 0.30, **host: Any) -> None:
        self.t = 1_000_000.0
        self.ticks = 0
        self.share = share
        self.extra: dict[str, Any] = dict(host)
        self.table = StaticTable(_rows(), None)
        self.table.host = self._host  # type: ignore[method-assign]
        self.engine = capacity.CapacityEngine(self.table, clock=lambda: self.t, self_pid=1)

    def _host(self) -> HostSample:
        used = None if self.share is None else int(round(self.share * LIMIT))
        limit = None if self.share is None else LIMIT
        self.ticks += 1800
        return _host(wall_used=used, wall_limit=limit, cpu_idle_ticks=self.ticks // 2, cpu_total_ticks=self.ticks,
                     **self.extra)

    def step(self, seconds: float = 10, **change: Any) -> capacity.CapacitySnapshot:
        if "share" in change:
            self.share = change.pop("share")
        self.extra.update(change)
        self.t += seconds
        return self.engine.sample((), SETTINGS)

    def run(self, seconds: float, every: float = 10, **change: Any) -> list[capacity.CapacitySnapshot]:
        if "share" in change:
            self.share = change.pop("share")
        self.extra.update(change)
        return [self.step(every) for _ in range(int(seconds // every))]


def _first(snaps: list[capacity.CapacitySnapshot], state: str, present: bool = True) -> int | None:
    for index, snap in enumerate(snaps):
        if (state in snap.states) == present:
            return index
    return None


def _entries(snaps: list[capacity.CapacitySnapshot], state: str) -> int:
    """How many times *state* was entered: what the notification ledger would send."""
    count, was = 0, False
    for snap in snaps:
        now = state in snap.states
        count += int(now and not was)
        was = now
    return count


# ---------------------------------------------------------------------------
# 1-3. The counters and the share
# ---------------------------------------------------------------------------


def test_the_wall_counters_are_all_or_nothing() -> None:
    """A Mac that lacks either counter, or answers zero for the limit, gives two ``None``: a
    missing count read as zero would say "empty" about a store nobody read, and a zero limit
    would make any use read as past the limit."""
    def reader(values: dict[str, int | None]) -> Any:
        return lambda name: values.get(name)

    used_key, limit_key = "vm.compressor.segment.total", "vm.compressor.segment.limit"
    assert procs.read_wall(reader({used_key: 394_016, limit_key: 1_234_882})) == (394_016, 1_234_882)
    assert procs.read_wall(reader({used_key: None, limit_key: 1_234_882})) == (None, None), "a missing count is not zero"
    assert procs.read_wall(reader({used_key: 394_016, limit_key: None})) == (None, None)
    assert procs.read_wall(reader({used_key: 394_016, limit_key: 0})) == (None, None), "a zero limit is unknown"
    assert procs.read_wall(reader({used_key: 0, limit_key: 1_234_882})) == (0, 1_234_882), "an empty store is read"

    def boom(_name: str) -> int | None:
        raise OSError("sysctl")

    assert procs.read_wall(boom) == (None, None)


def _machine(used: int | None, limit: int | None) -> capacity.Machine:
    return capacity.Machine(ram_total=48 * GIB, wanted=40 * GIB, available=6 * GIB, wall_used=used, wall_limit=limit)


def test_the_share_is_used_over_limit_and_never_guessed() -> None:
    """The share is used over limit: the two counters swapped would read 0.9 as 1.11 and so as
    "full". Above the limit it is 1 (the contract's range); with either counter unread it is
    ``None`` and nothing is claimed."""
    assert capacity.wall_share(_machine(394_016, 1_234_882)) is not None
    assert abs(capacity.wall_share(_machine(394_016, 1_234_882)) - 0.3191) < 0.0001  # type: ignore[operator]
    assert capacity.wall_share(_machine(900, 1000)) == 0.9
    assert capacity.wall_share(_machine(1300, 1000)) == 1.0, "a share above the limit is drawn as full, not 130%"
    assert capacity.wall_share(_machine(None, 1000)) is None
    assert capacity.wall_share(_machine(900, None)) is None
    assert capacity.wall_share(_machine(900, 0)) is None
    assert capacity.wall_share(None) is None
    # Defaults: a Machine built without the counters claims nothing.
    assert capacity.wall_share(capacity.Machine(ram_total=1, wanted=1, available=1)) is None
    assert capacity.wall_pct(0.899) == 89 and capacity.wall_pct(0.90) == 90, "rounded down: 89.9% is not 90%"


def test_the_live_table_reads_both_counters() -> None:
    """The real table reads the two counters each pass, read-only, and they agree with
    ``sysctl``'s own reading of the limit (which does not move)."""
    if sys.platform != "darwin":
        return
    table = procs.LibprocTable(thermal=lambda: "nominal")
    host = table.host()
    assert host is not None and host.wall_used is not None and host.wall_limit is not None, host
    assert host.wall_limit > 0 and 0 <= host.wall_used, (host.wall_used, host.wall_limit)
    done = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.compressor.segment.limit"], capture_output=True, text=True, timeout=10)
    assert done.returncode == 0 and int(done.stdout.strip()) == host.wall_limit, (done.stdout, host.wall_limit)


# ---------------------------------------------------------------------------
# 4-8. The states
# ---------------------------------------------------------------------------


def test_at_ninety_percent_the_state_is_critical_with_the_wall_sentence() -> None:
    """At 90% for 30 s the state is critical (on 4 December the Mac read 93.5 to 94.4% the
    evening macOS ended 4,259 processes), and the sentence says what the share is and what
    happens at the limit. It clears after two minutes below."""
    sim = WallSim(0.30)
    sim.step()
    snaps = sim.run(60, share=0.93)
    assert _first(snaps, capacity.STATE_CRITICAL) == 3, [s.states for s in snaps]  # 30 s at 10 s a pass
    held = snaps[3]
    assert held.state == "critical" and held.severity == "crit", held.state
    assert held.reason == "Compressed memory is at 93% of what macOS allows; macOS ends processes at the limit.", held.reason
    assert capacity.headroom_token(held) == "mem!"
    clearing = sim.run(200, share=0.85)
    assert _first(clearing, capacity.STATE_CRITICAL, present=False) == 12, [s.states for s in clearing]
    assert clearing[0].reason == (
        "Compressed memory reached 90% of what macOS allows within the last 2 minutes and it is at 85% now; "
        "macOS ends processes at the limit."
    ), clearing[0].reason
    # Exactly 90% is at the line ("at WALL_AT"); 89.9% is below it, however long it holds.
    at_line = WallSim(0.90)
    assert "critical" in at_line.run(60)[-1].states, "exactly 90% did not raise critical"
    below = WallSim(0.899)
    assert all("critical" not in s.states for s in below.run(600)), "89.9% raised critical"


def test_from_eighty_percent_the_soft_wall_state_holds() -> None:
    """From 80% for a minute the soft state ``wall`` holds, severity warn, with its own
    sentence; it is not critical, and it clears after two minutes under 80%."""
    sim = WallSim(0.30)
    sim.step()
    snaps = sim.run(120, share=0.84)
    assert _first(snaps, "wall") == 6, [s.states for s in snaps]  # 60 s
    shown = snaps[6]
    assert shown.state == "wall" and shown.severity == "warn" and "critical" not in shown.states, shown.states
    assert shown.reason == "Compressed memory is at 84% of what macOS allows; macOS ends processes at the limit.", shown.reason
    assert all("wall" not in s.states for s in WallSim(0.799).run(600)), "79.9% raised the wall"
    assert "wall" in WallSim(0.80).run(90)[-1].states, "exactly 80% did not raise the wall"
    clearing = sim.run(200, share=0.70)
    assert _first(clearing, "wall", present=False) == 12, [s.states for s in clearing]


def test_a_share_around_ninety_does_not_flap() -> None:
    """A share swinging around the line raises critical once and clears it once: one notice,
    not one per swing (SPEC 4.6: a rule that floods on ordinary traffic is worse than none).
    A swing shorter than the raise window raises nothing at all."""
    sim = WallSim(0.85)
    sim.step()
    swings: list[capacity.CapacitySnapshot] = []
    for index in range(60):  # 10 minutes, 0.91 and 0.89 in turn
        swings.append(sim.step(share=0.91 if index % 2 == 0 else 0.89))
    assert _entries(swings, "critical") == 0, "a 10 s swing above 90% raised critical"
    held = sim.run(40, share=0.92)
    assert "critical" in held[-1].states
    swinging = [sim.step(share=0.89 if i % 2 == 0 else 0.91) for i in range(60)]
    assert all("critical" in s.states for s in swinging), "a dip under 90% for 10 s cleared critical"
    after = sim.run(300, share=0.85)
    assert _entries(held + swinging + after, "critical") == 1
    assert "critical" not in after[-1].states


def test_an_unread_share_claims_nothing() -> None:
    """With the counters gone nothing is raised, and a held state ends after the clear
    window: the panel claims nothing it cannot read, and one unread pass drops nothing."""
    assert all(s.states == () for s in WallSim(None).run(600)), "an unread share raised a state"
    sim = WallSim(0.95)
    sim.step()
    sim.run(40)
    assert "critical" in sim.step().states
    gone = sim.run(200, share=None)
    assert "critical" in gone[0].states, "one unread pass dropped the state"
    assert _first(gone, "critical", present=False) == 12, [s.states for s in gone]
    assert gone[0].machine is not None and gone[0].machine.wall_used is None and gone[0].machine.wall_limit is None
    # A zero limit from the table is unknown too, never a share.
    zero = WallSim(0.5)
    zero.table.host = lambda: _host(wall_used=500, wall_limit=0)  # type: ignore[method-assign]
    snap = zero.step()
    assert snap.machine is not None and capacity.wall_share(snap.machine) is None and snap.machine.wall_limit is None


def test_the_wall_comes_after_swapping_and_before_heat() -> None:
    """The order is ``critical, swapping, wall, heat, cpu, few_left``: the answer is ``no``
    while the Mac swaps and only ``tight`` near the wall, so swapping is shown first; the wall
    is shown before heat, CPU and few left because it is the one tied to processes ending."""
    assert capacity.STATE_PRECEDENCE == ("critical", "swapping", "wall", "heat", "cpu", "few_left")
    hot = WallSim(0.84, thermal="heavy")
    hot.step()
    snap = hot.run(120)[-1]
    assert snap.states == ("wall", "heat") and snap.state == "wall", snap.states
    # At the wall's critical the soft state still holds beneath it (every state that holds is listed).
    deep = WallSim(0.95)
    deep.step()
    last = deep.run(120)[-1]
    assert last.states[:2] == ("critical", "wall"), last.states
    # The cold first pass (the command line's one-shot read) says what the one reading shows.
    once = capacity.collect_once((), SETTINGS, table=StaticTable(_rows(), _host(wall_used=950, wall_limit=1000)),
                                 cpu_window=0.0, self_pid=0)
    assert once.state == "critical" and once.reason.startswith("Compressed memory is at 95%"), (once.state, once.reason)


def test_every_reader_of_the_states_knows_the_wall() -> None:
    """Each list or mapping of the states is checked against the precedence, so a state added
    to one and forgotten in another fails here instead of drawing a raw key or no colour."""
    states = set(capacity.STATE_PRECEDENCE)
    assert capacity.STATE_WALL == "wall" and "wall" in states
    assert set(capacity.STATE_WORDS) == states | {"calm"}, set(capacity.STATE_WORDS) ^ (states | {"calm"})
    assert set(capacity.STATE_SEVERITY) == states | {"calm"}, set(capacity.STATE_SEVERITY) ^ (states | {"calm"})
    assert capacity.STATE_WORDS["wall"] == "near the memory limit"
    assert capacity.STATE_SEVERITY["wall"] == "warn"
    assert set(notify._CAPACITY_SOFT_STATES) == states - {"critical"}, notify._CAPACITY_SOFT_STATES  # noqa: SLF001
    assert (capacity.WALL_NEAR, capacity.WALL_AT) == (0.80, 0.90)
    # The engine keeps one latch per state of the precedence.
    assert set(WallSim().engine._latches) == states  # noqa: SLF001
    # The display key sees the wall move by 5 points and a system process appear.
    base = capacity.CapacitySnapshot(sampled_at=1.0, machine=_machine(300, 1000))
    assert base.display_key() != capacity.CapacitySnapshot(sampled_at=1.0, machine=_machine(400, 1000)).display_key()
    big = capacity.SystemProc(name="orbitd", footprint=3 * GIB, compressed=GIB, pid=77)
    assert base.display_key() != capacity.CapacitySnapshot(sampled_at=1.0, machine=_machine(300, 1000), system_big=(big,)).display_key()


def _notify_snapshot(cap: capacity.CapacitySnapshot, soft: bool) -> Any:
    settings = dict(notify.SETTINGS_DEFAULTS)
    settings["capacity_notify_soft_states"] = soft
    return SimpleNamespace(capacity=cap, settings=settings)


def test_the_wall_notifies_through_critical_and_the_soft_switch() -> None:
    """At the wall the existing ``capacity:critical`` notice carries the wall's own sentence;
    ``capacity:state:wall`` is sent only with ``capacity_notify_soft_states`` on, like the other
    soft states (a notice on by default for a state that can hold all evening floods)."""
    sim = WallSim(0.30)
    sim.step()
    crit = sim.run(40, share=0.93)[-1]
    events = notify._capacity_conditions(_notify_snapshot(crit, soft=False))  # noqa: SLF001
    assert "capacity:critical" in events, events
    assert events["capacity:critical"].subtitle.startswith("Compressed memory is at 93% of what macOS allows"), events
    assert "capacity:state:wall" not in events
    near = WallSim(0.30)
    near.step()
    soft_snap = near.run(70, share=0.85)[-1]
    assert soft_snap.state == "wall"
    assert notify._capacity_conditions(_notify_snapshot(soft_snap, soft=False)) == {}  # noqa: SLF001
    on = notify._capacity_conditions(_notify_snapshot(soft_snap, soft=True))  # noqa: SLF001
    assert set(on) == {"capacity:state:wall"}, set(on)
    event = on["capacity:state:wall"]
    assert event.title.endswith("near the memory limit") and "85%" in event.subtitle, event
    assert event.message.startswith("largest holder:"), event.message


# ---------------------------------------------------------------------------
# 11-13. system_big
# ---------------------------------------------------------------------------

TOP_FIXTURE = """Processes: 798 total, 8 running, 5 stuck, 785 sleeping, 7240 threads
2026/12/05 00:19:39
Load Avg: 28.53, 39.09, 26.14
CPU usage: 36.40% user, 28.0% sys, 35.59% idle
SharedLibs: 512M resident, 53M data, 56M linkedit.
MemRegions: 1496551 total, 17G resident, 196M private, 4550M shared.
PhysMem: 47G used (7706M wired, 19G compressor), 301M unused.
VM: 457T vsize, 6144M framework vsize, 100568(0) swapins, 538858(0) swapouts.
Networks: packets: 2054680/2695M in, 1307646/1746M out.
Disks: 31929839/582G read, 3549641/49G written.

PID    MEM   CMPRS COMMAND
15992  3789M 3913M com.orbit.Virtua
644    1553M+ 40M-  OrbitTerm
407    2G    153M  OrbitServer
70480  1396M 1035M Orbit Helper (
108    1088M 0B    node
7001   1023M 12K   lumend
71571  969M  683M  Orbit Helper (
"""


def test_top_rows_parse_with_units_and_marks() -> None:
    """``top``'s own format: a header block, then ``pid mem cmprs command`` with units B, K, M
    and G and a trailing + or - when a figure moved. A row it cannot read makes the whole call
    a failure, never a shorter list that would read as "nothing else is big"."""
    assert capacity.parse_top_size("3789M") == 3789 * MIB
    assert capacity.parse_top_size("1553M+") == 1553 * MIB
    assert capacity.parse_top_size("40M-") == 40 * MIB
    assert capacity.parse_top_size("2G") == 2 * GIB
    assert capacity.parse_top_size("12K") == 12 * 1024
    assert capacity.parse_top_size("0B") == 0
    assert capacity.parse_top_size("1.5G") == int(1.5 * GIB)
    assert capacity.parse_top_size("lots") is None and capacity.parse_top_size("") is None
    rows = capacity.parse_top(TOP_FIXTURE)
    assert rows is not None and len(rows) == 7, rows
    assert [(r.name, r.footprint, r.compressed, r.pid) for r in rows[:3]] == [
        ("com.orbit.Virtua", 3789 * MIB, 3913 * MIB, 15992),
        ("OrbitServer", 2 * GIB, 153 * MIB, 407),
        ("OrbitTerm", 1553 * MIB, 40 * MIB, 644),
    ], rows[:3]
    assert rows[3].name == "Orbit Helper (", rows[3]
    assert capacity.parse_top("no header here\n1 2 3 4\n") is None
    assert capacity.parse_top(TOP_FIXTURE + "garbage line\n") is None
    assert capacity.parse_top(TOP_FIXTURE.replace("2G    153M", "2Q    153M")) is None
    assert capacity.parse_top(None) is None


class FakeTop:
    """A recording stand-in for the runner: never starts a process."""

    def __init__(self, outputs: list[Any] | None = None) -> None:
        self.outputs = list(outputs or [TOP_FIXTURE])
        self.calls: list[tuple[tuple[str, ...], float]] = []

    def __call__(self, argv: Any, timeout: float) -> str:
        self.calls.append((tuple(argv), timeout))
        out = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        if isinstance(out, Exception):
            raise out
        return out


def _sync(fn: Any) -> None:
    fn()


def test_the_top_scan_calls_once_in_300_seconds_with_its_bound() -> None:
    """At most one call every 300 s (one cost 1.7 to 1.9 s of CPU here), bounded at 10 s, with the
    exact command of 15.7; reads in between answer from the last call."""
    runner = FakeTop()
    scan = capacity.SystemBigScan(runner, start=_sync, first_read=1)
    rows, note = scan.read(1000.0)
    assert note == "" and [r.name for r in rows] == ["com.orbit.Virtua", "OrbitServer", "OrbitTerm", "Orbit Helper (", "node"], rows
    assert runner.calls == [(("/usr/bin/top", "-l", "1", "-o", "mem", "-n", "30", "-stats", "pid,mem,cmprs,command"), 10.0)]
    for later in (1010.0, 1100.0, 1299.0):
        scan.read(later)
    assert len(runner.calls) == 1, runner.calls
    scan.read(1300.0)
    assert len(runner.calls) == 2, runner.calls
    # A clock that steps back is a fresh start, not a long wait.
    scan.read(900.0)
    assert len(runner.calls) == 3, runner.calls


def test_the_top_scan_lists_only_a_gigabyte_and_skips_the_users_own() -> None:
    """1 GB or more (1023 MB and 969 MB are not listed), and a pid the pass already read as
    the user's own is left out, so no process is listed twice."""
    scan = capacity.SystemBigScan(FakeTop(), start=_sync, first_read=1)
    rows, _note = scan.read(1.0, frozenset({644}))
    assert [r.pid for r in rows] == [15992, 407, 70480, 108], rows
    assert all(r.footprint >= GIB for r in rows)


def test_the_top_scan_keeps_a_list_through_one_failure_then_drops_it() -> None:
    """A failed or slow call leaves the last list for one more interval (a busy Mac can miss
    one), and the second in a row empties it with a note: an older list would be a guess."""
    runner = FakeTop([TOP_FIXTURE, OSError("exit 1"), OSError("exit 1"), TOP_FIXTURE])
    scan = capacity.SystemBigScan(runner, start=_sync, first_read=1)
    assert len(scan.read(0.0)[0]) == 5
    kept, note = scan.read(300.0)
    assert len(kept) == 5 and note == "", (kept, note)
    dropped, note = scan.read(600.0)
    assert dropped == () and note == capacity.NOTE_SYSTEM_BIG_UNREAD, (dropped, note)
    back, note = scan.read(900.0)
    assert len(back) == 5 and note == "", "a good call after failures lists again"
    # Slow: a call that returns after its 10 s bound counts as failed.
    clock = [0.0]

    def slow(argv: Any, timeout: float) -> str:
        clock[0] += 10.5
        return TOP_FIXTURE

    slow_scan = capacity.SystemBigScan(slow, start=_sync, first_read=1, monotonic=lambda: clock[0])
    assert slow_scan.read(0.0)[0] == ()
    assert slow_scan.read(300.0) == ((), capacity.NOTE_SYSTEM_BIG_UNREAD)
    # Output that is not top's is a failure too, never an empty Mac.
    junk = capacity.SystemBigScan(FakeTop(["Usage: top [-a]\n"]), start=_sync, first_read=1)
    junk.read(0.0)
    assert junk.read(300.0) == ((), capacity.NOTE_SYSTEM_BIG_UNREAD)


def test_the_top_scan_never_runs_inside_the_pass() -> None:
    """By default the call runs on its own thread: a read returns at once while ``top`` is
    still running, and the panel's launch pass starts no call at all (``first_read`` 2)."""
    gate = threading.Event()
    calls: list[float] = []
    threads: list[threading.Thread] = []

    def blocking(argv: Any, timeout: float) -> str:
        calls.append(time.monotonic())
        threads.append(threading.current_thread())
        gate.wait(5)
        return TOP_FIXTURE

    scan = capacity.SystemBigScan(blocking)
    assert scan.read(0.0) == ((), "") and calls == [], "the first read started a call"
    started = time.monotonic()
    rows, _note = scan.read(10.0)
    assert time.monotonic() - started < 1.0 and rows == (), "the read waited for top"
    deadline = time.monotonic() + 5
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(calls) == 1 and calls[0] - started >= 0
    assert threads and threads[0] is not threading.main_thread(), "top ran on the reading thread"
    scan.read(20.0)
    assert len(calls) == 1, "a second call started while the first ran"
    gate.set()
    assert scan.wait(5)
    assert len(scan.read(30.0)[0]) == 5, "the finished call's rows are read on the next pass"


def test_the_engine_lists_system_big_without_the_users_own() -> None:
    """Through the engine: the snapshot carries ``system_big``, the largest first, without a
    pid the pass read as the user's own (pid 644 is one here)."""
    rows = _rows()
    rows[644] = dict(ppid=1, uid=UID, ruid=UID, start_us=7, footprint=1553 * MIB, argv=("/opt/orbit/OrbitTerm",),
                     path="/opt/orbit/OrbitTerm", cwd="/work/orbit")
    scan = capacity.SystemBigScan(FakeTop(), start=_sync, first_read=1)
    engine = capacity.CapacityEngine(StaticTable(rows, _host()), clock=lambda: 5.0, self_pid=1, system_big=scan)
    snap = engine.sample((), SETTINGS)
    assert [(p.name, p.footprint, p.compressed) for p in snap.system_big] == [
        ("com.orbit.Virtua", 3789 * MIB, 3913 * MIB),
        ("OrbitServer", 2 * GIB, 153 * MIB),
        ("Orbit Helper (", 1396 * MIB, 1035 * MIB),
        ("node", 1088 * MIB, 0),
    ], snap.system_big
    # Without a scan the field is empty, never invented.
    assert capacity.CapacityEngine(StaticTable(_rows(), _host()), clock=lambda: 5.0, self_pid=1).sample().system_big == ()
    # The one-shot read runs the call once with the first pass and waits for it before the second.
    runner = FakeTop()
    once = capacity.collect_once((), SETTINGS, table=StaticTable(_rows(), _host()), cpu_window=0.0, self_pid=0,
                                 system_big_runner=runner)
    assert len(runner.calls) == 1 and len(once.system_big) == 5, (runner.calls, once.system_big)
    quick = FakeTop()
    capacity.collect_once((), SETTINGS, table=StaticTable(_rows(), _host()), passes=1, self_pid=0, system_big_runner=quick)
    assert quick.calls == [], "the quick form (the doctor) ran top"


def test_the_monitor_reads_top_only_beside_the_live_table_and_from_its_second_pass() -> None:
    """The panel's monitor gets a scan only beside the real table (a fixture never reaches the
    machine), and its first pass starts no call."""
    table = StaticTable(_rows(), _host())
    quiet = capacity.CapacityMonitor(settings=lambda: {}, table=table)
    assert quiet._engine is not None and quiet._engine._system_big is None  # noqa: SLF001
    runner = FakeTop()
    clock = [100.0]
    wired = capacity.CapacityMonitor(settings=lambda: {}, table=table, clock=lambda: clock[0], system_big_runner=runner)
    wired.refresh(force=True)
    assert runner.calls == [], "the launch pass started top"
    clock[0] += 10
    wired.refresh(force=True)
    scan = wired._engine._system_big  # type: ignore[union-attr]  # noqa: SLF001
    assert scan is not None and scan.wait(5)
    assert len(runner.calls) == 1, runner.calls


# ---------------------------------------------------------------------------
# Runner (no pytest needed)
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
