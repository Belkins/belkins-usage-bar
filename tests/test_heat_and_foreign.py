"""Heat from the level macOS publishes, and other users' heavy processes (SPEC-CAPACITY 13.10).

Heat: ``NSProcessInfo.thermalState`` read ``fair`` while the notify key
``com.apple.system.thermalpressurelevel`` read 2 (heavy) in 48 of 48 samples over
23 minutes of load, so the heat state, which needed ``serious``, could not be
raised that evening. The engine now reads the key (0 nominal, 1 moderate,
2 heavy, 3 trapping, 4 sleeping) with ``NSProcessInfo`` as the fallback, and heat
is raised by heavy or above held for 60 s and cleared by nominal or moderate
held for 120 s.

Other users: libproc tells a user process nothing about another user's processes
(216 of 685 on that Mac). One ``ps`` call a minute, bounded at 2 s, lists those
of 1 GB or more, marked ``resident``; their size is added to no figure computed
from footprints.

No test here starts ``ps`` or reads another process: the runner is a fake, the
table a :class:`~cc_usage_widget.procs.StaticTable` with synthetic names. The one
live read is the heat level of this Mac, asserted only to be a known word. Run::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_heat_and_foreign.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, procs  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
KNOWN_WORDS = ("nominal", "moderate", "heavy", "trapping", "sleeping", "unknown")


def _host(**over: Any) -> HostSample:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB, free=1 * GIB, purgeable=1 * GIB, inactive=12 * GIB, file_backed=9 * GIB,
        compressor_occupied=9 * GIB, compressor_stored=57 * GIB, swap_used=2 * GIB, swap_total=20 * GIB,
        pressure=procs.PRESSURE_NORMAL, load1=2.0, load5=2.0, load15=2.0, ncpu=18,
        cpu_idle_ticks=500, cpu_total_ticks=1000, thermal="nominal", disk_free=600 * GIB, disk_total=1800 * GIB,
    )
    base.update(over)
    return HostSample(**base)


def _rows() -> dict[int, dict[str, Any]]:
    return {
        100: dict(ppid=1, uid=UID, ruid=UID, start_us=5_000_100, footprint=600 * MIB, argv=("claude",),
                  path="/opt/claude/versions/2.1.0", cwd="/work/orbit"),
        200: dict(ppid=1, uid=UID, ruid=UID, start_us=5_000_200, footprint=2 * GIB, argv=("Big",),
                  path="/Applications/Big.app/Contents/MacOS/Big", cwd="/"),
    }


class HeatSim:
    """A Mac whose heat level changes over a fake clock, ten seconds a step."""

    def __init__(self, first: str = "nominal") -> None:
        self.t = 2_000_000.0
        self.thermal = first
        self.table = StaticTable(_rows(), None)
        self.table.host = lambda: _host(thermal=self.thermal)  # type: ignore[method-assign]
        self.engine = capacity.CapacityEngine(self.table, clock=lambda: self.t, self_pid=1)
        self.first = self.engine.sample()

    def hold(self, thermal: str, seconds: float, every: float = 2.0) -> list[capacity.CapacitySnapshot]:
        self.thermal = thermal
        out = []
        for _ in range(int(seconds // every)):
            self.t += every
            out.append(self.engine.sample())
        return out


def _heat(snap: capacity.CapacitySnapshot) -> bool:
    return capacity.STATE_HEAT in snap.states


# ---------------------------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------------------------


def _boom() -> Any:
    raise AssertionError("the fallback was read while the key could be read")


def test_each_level_of_the_notify_key_is_its_word() -> None:
    for value, word in ((0, "nominal"), (1, "moderate"), (2, "heavy"), (3, "trapping"), (4, "sleeping")):
        assert procs.ThermalReader(level=lambda v=value: v, fallback=_boom)() == word, (value, word)


def test_the_key_wins_over_process_info() -> None:
    """The measured evening: the key said heavy while NSProcessInfo said fair."""
    assert procs.ThermalReader(level=lambda: 2, fallback=lambda: "fair")() == "heavy"


def test_the_fallback_maps_process_info_words_to_levels() -> None:
    for word, level in (("nominal", "nominal"), ("fair", "moderate"), ("serious", "heavy"), ("critical", "trapping")):
        got = procs.ThermalReader(level=lambda: None, fallback=lambda w=word: w)()
        assert got == level, (word, got, level)


def test_an_unreadable_key_falls_back_and_nothing_raises() -> None:
    def raising() -> int:
        raise OSError("no notify")

    assert procs.ThermalReader(level=raising, fallback=lambda: "serious")() == "heavy"
    assert procs.ThermalReader(level=lambda: 9, fallback=lambda: "fair")() == "moderate", "9 is no level"
    assert procs.ThermalReader(level=lambda: True, fallback=lambda: "nominal")() == "nominal", "a bool is no level"
    assert procs.ThermalReader(level=lambda: None, fallback=lambda: "unknown")() == "unknown"
    assert procs.ThermalReader(level=raising, fallback=lambda: (_ for _ in ()).throw(OSError()))() == "unknown"


def test_the_live_table_reads_heat_through_its_reader() -> None:
    table = procs.LibprocTable(thermal=lambda: "trapping")
    host = table.host()
    assert host is not None and host.thermal == "trapping", host


def test_the_real_reader_answers_a_known_word() -> None:
    """The one live read: this Mac's level, whatever it is now, is one of the words."""
    level = procs.NotifyLevel()
    first = level()
    assert first is None or isinstance(first, int), first
    token = level._token  # noqa: SLF001
    level()
    assert level._token == token, "the key was registered again"  # noqa: SLF001
    assert procs.ThermalReader()() in KNOWN_WORDS


# ---------------------------------------------------------------------------------------------
# The latch
# ---------------------------------------------------------------------------------------------


def test_heavy_raises_heat_after_60_seconds_and_not_before() -> None:
    sim = HeatSim()
    assert not _heat(sim.first)
    snaps = sim.hold("heavy", 70)
    held = [index for index, snap in enumerate(snaps) if _heat(snap)]
    # The hold is timed from the first reading that shows heavy (step 0); readings are 2 s
    # apart, so step 29 is 58 s after it and step 30 is 60 s.
    assert not _heat(snaps[29]), "raised before 60 s"
    assert held and held[0] == 30, held
    assert snaps[30].reason == "The Mac is running hot: thermal pressure is heavy.", snaps[30].reason


def test_trapping_and_sleeping_raise_it_too() -> None:
    for word in ("trapping", "sleeping"):
        sim = HeatSim()
        assert _heat(sim.hold(word, 62)[-1]), word


def test_moderate_never_raises_heat() -> None:
    sim = HeatSim()
    assert not any(_heat(s) for s in sim.hold("moderate", 600, every=10))


def test_heat_clears_after_120_seconds_of_nominal_or_moderate() -> None:
    for calm in ("moderate", "nominal"):
        sim = HeatSim()
        assert _heat(sim.hold("heavy", 62)[-1])
        snaps = sim.hold(calm, 130)
        # Timed from the first calm reading (step 0): 118 s is step 59, 120 s is step 60.
        assert _heat(snaps[59]), (calm, "cleared before 120 s")
        assert not _heat(snaps[60]), (calm, [s.states for s in snaps[55:62]])
        assert snaps[0].reason == (
            f"The Mac was running hot within the last 2 minutes: thermal pressure is {calm} now."
        ), snaps[0].reason


def test_an_unknown_level_neither_raises_nor_clears() -> None:
    sim = HeatSim()
    assert not any(_heat(s) for s in sim.hold("unknown", 300, every=10))
    assert _heat(sim.hold("heavy", 62)[-1])
    assert all(_heat(s) for s in sim.hold("unknown", 300, every=10))


def test_one_tone_for_each_heat_level() -> None:
    """``capacity.heat_tone`` is the one map from a level to its tone, read where the Heat row
    is drawn: heavy warns, trapping and sleeping are critical (macOS is slowing the Mac),
    nominal, moderate and unknown are plain. The old words ``serious`` and ``critical`` no
    longer reach a machine reading, so they have no tone of their own."""
    assert capacity.heat_tone("heavy") == "warn"
    assert (capacity.heat_tone("trapping"), capacity.heat_tone("sleeping")) == ("crit", "crit")
    for plain in ("nominal", "moderate", "unknown", "", "serious", "critical"):
        assert capacity.heat_tone(plain) == "", plain


# ---------------------------------------------------------------------------------------------
# Other users' heavy processes
# ---------------------------------------------------------------------------------------------

PS_OUTPUT = "\n".join(
    [
        "   88    88  3145728 /System/Library/PrivateFrameworks/Fake.framework/Resources/WindowServer",
        "  412     0   204800 /usr/libexec/smalld",
        f"  200 {UID}  4194304 /Applications/Big.app/Contents/MacOS/Big",
        "  777   501  1048576 /Applications/Orbit Tool.app/Contents/MacOS/Orbit Tool",
        "   95    -2  1572864 /usr/libexec/nobodyd",
    ]
)
"""pid, uid, resident KiB, executable. 88 holds 3 GB (listed); 412 holds 200 MB (not);
200 is this user's own (read by libproc, never listed twice); 777 holds exactly 1 GB
(listed, unless it is this user's); 95 is ``nobody``, whose uid ``ps`` prints as -2."""


class FakeRunner:
    def __init__(self, output: Any = PS_OUTPUT, error: BaseException | None = None) -> None:
        self.output, self.error = output, error
        self.calls: list[tuple[tuple[str, ...], float]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> str:
        self.calls.append((tuple(argv), timeout))
        if self.error is not None:
            raise self.error
        return self.output


def _engine(runner: Any = None, *, clock: list[float] | None = None, **scan: Any) -> capacity.CapacityEngine:
    clock = clock if clock is not None else [3_000_000.0]
    foreign = capacity.ForeignScan(runner, **scan) if runner is not None else None
    return capacity.CapacityEngine(StaticTable(_rows(), _host()), clock=lambda: clock[0], self_pid=1, foreign=foreign)


def _resident_rows(snap: capacity.CapacitySnapshot) -> list[capacity.ToolGroup]:
    return [g for g in snap.other_apps if g.kind == capacity.KIND_RESIDENT]


def test_a_3_gb_process_of_another_user_is_listed_and_a_200_mb_one_is_not() -> None:
    runner = FakeRunner()
    snap = _engine(runner).sample()
    rows = _resident_rows(snap)
    labels = [g.label for g in rows]
    expected = ["WindowServer (resident)", "nobodyd (resident)"] + ([] if UID == 501 else ["Orbit Tool (resident)"])
    assert labels == expected, labels
    window = rows[0]
    assert (window.footprint, window.resident, window.procs) == (3 * GIB, 3 * GIB, 1), window
    assert window.key == "resident:88"
    assert runner.calls == [(("/bin/ps", "-axo", "pid=,uid=,rss=,comm="), 2.0)], runner.calls
    assert snap.notes == ()


def test_a_process_of_this_user_is_not_listed_twice() -> None:
    snap = _engine(FakeRunner()).sample()
    assert not any(g.label.startswith("Big (resident)") for g in snap.other_apps), snap.other_apps
    assert [g.label for g in snap.other_apps if g.kind == capacity.KIND_APP] == ["Big"], snap.other_apps


def test_a_foreign_row_never_shows_a_path_or_an_argument() -> None:
    out = "\n".join(
        [
            "   90    88  2097152 /private/work/orbit/secret-folder/WindowServer",
            "   91    88  2097152 /usr/bin/postgres: writer --password=hunter2",
        ]
    )
    rows = _resident_rows(_engine(FakeRunner(out)).sample())
    labels = [g.label for g in rows]
    assert labels[0] == "WindowServer (resident)", labels
    for label in labels:
        assert "/" not in label and "orbit" not in label and "hunter2" not in label, label


def test_a_foreign_row_changes_no_figure_computed_from_footprints() -> None:
    plain = _engine(None).sample()
    with_foreign = _engine(FakeRunner()).sample()
    assert _resident_rows(with_foreign) and not _resident_rows(plain)
    assert with_foreign.machine is not None and plain.machine is not None
    assert with_foreign.machine.wanted == plain.machine.wanted == 600 * MIB + 2 * GIB
    assert with_foreign.headroom == plain.headroom and with_foreign.headroom_now == plain.headroom_now
    assert with_foreign.per_session == plain.per_session == 600 * MIB
    assert with_foreign.machine.available == plain.machine.available
    assert with_foreign.state == plain.state


def test_garbage_output_leaves_no_row_and_one_note() -> None:
    for out in ("hello there\n", "", "   88    88  lots /x/WindowServer\n", PS_OUTPUT + "\nnot a row", None):
        snap = _engine(FakeRunner(out)).sample()
        assert _resident_rows(snap) == [], out
        assert snap.notes == ("other users' processes could not be listed",), (out, snap.notes)


def test_a_failed_or_timed_out_call_leaves_no_row_and_one_note() -> None:
    for error in (subprocess.TimeoutExpired(["/bin/ps"], 2.0), OSError("exit 1"), TimeoutError()):
        snap = _engine(FakeRunner(error=error)).sample()
        assert _resident_rows(snap) == [] and snap.notes == ("other users' processes could not be listed",), error


def test_a_call_slower_than_2_seconds_is_dropped() -> None:
    ticks = iter([10.0, 12.5])
    snap = _engine(FakeRunner(), monotonic=lambda: next(ticks)).sample()
    assert _resident_rows(snap) == [] and snap.notes == ("other users' processes could not be listed",)
    ticks_ok = iter([10.0, 11.9])
    assert _resident_rows(_engine(FakeRunner(), monotonic=lambda: next(ticks_ok)).sample())


def test_ps_runs_at_most_once_a_minute() -> None:
    runner = FakeRunner()
    clock = [3_000_000.0]
    engine = _engine(runner, clock=clock)
    for offset in (0.0, 10.0, 30.0, 59.0):
        clock[0] = 3_000_000.0 + offset
        snap = engine.sample()
        assert _resident_rows(snap), offset
    assert len(runner.calls) == 1, runner.calls
    clock[0] = 3_000_000.0 + 61.0
    engine.sample()
    assert len(runner.calls) == 2, runner.calls
    # A failure waits its minute too, rather than a failing call every pass.
    failing = FakeRunner(error=OSError("exit 1"))
    clock2 = [5_000_000.0]
    engine2 = _engine(failing, clock=clock2)
    for offset in (0.0, 10.0, 50.0):
        clock2[0] = 5_000_000.0 + offset
        engine2.sample()
    assert len(failing.calls) == 1, failing.calls


def test_only_the_live_monitor_runs_ps_unless_given_a_runner() -> None:
    table = StaticTable(_rows(), _host())
    quiet = capacity.CapacityMonitor(settings=lambda: {}, table=table)
    assert quiet._engine is not None and quiet._engine._foreign is None  # noqa: SLF001
    runner = FakeRunner()
    wired = capacity.CapacityMonitor(settings=lambda: {}, table=table, foreign_runner=runner)
    snap = wired.refresh(force=True)
    assert snap is not None and _resident_rows(snap), snap
    once = capacity.collect_once(table=table, cpu_window=0, foreign_runner=FakeRunner())
    assert _resident_rows(once)


_TABLE_READS = ("pids", "info", "usage", "cwd", "argv", "env_value", "path", "host")
"""Every method of the live table that reads a process or the host."""


def test_only_the_real_table_reads_live_processes() -> None:
    """One predicate decides whether the machine itself may be asked (``ps`` for other users):
    true for the libproc table, false for a fixture, any wrapper and ``None``. Building the
    real table reads no process (each reading method is booby-trapped here), so asking the
    predicate costs nothing. The CLI used to compare a class NAME with a text: a rename would
    have dropped other users' rows with no error."""
    assert capacity.reads_live_processes is procs.reads_live_processes, "two rules for one question"
    assert procs.reads_live_processes(StaticTable(_rows(), _host())) is False
    assert procs.reads_live_processes(None) is False

    class Wrapper:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

    if sys.platform != "darwin":
        return
    saved = {name: getattr(procs.LibprocTable, name) for name in _TABLE_READS}

    def trap(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("building the table read a process")

    try:
        for name in _TABLE_READS:
            setattr(procs.LibprocTable, name, trap)
        real = procs.LibprocTable(thermal=lambda: "nominal")
        assert procs.reads_live_processes(real) is True
        assert procs.reads_live_processes(Wrapper(real)) is False
    finally:
        for name, method in saved.items():
            setattr(procs.LibprocTable, name, method)


def _beside_the_real_table(run: Any) -> tuple[Any, FakeRunner]:
    """Run *run* with the predicate patched to true, the default table a fixture and
    ``run_ps`` a recorder: the live path, with no real table and no real ``ps``."""
    runner = FakeRunner()
    table = StaticTable(_rows(), _host())
    saved = (capacity.run_ps, capacity.reads_live_processes, capacity.default_table)
    capacity.run_ps = runner  # type: ignore[assignment]
    capacity.reads_live_processes = lambda t: t is table  # type: ignore[assignment]
    capacity.default_table = lambda: table  # type: ignore[assignment]
    try:
        return run(), runner
    finally:
        capacity.run_ps, capacity.reads_live_processes, capacity.default_table = saved  # type: ignore[assignment]


def test_the_live_monitor_runs_ps_once_by_default() -> None:
    """The panel builds its monitor with no table and no runner (app.py): beside the real
    table it lists another user's 3 GB process, through one ``ps`` call. This is the
    production path; dropping the default would empty those rows with every test green."""
    snap, runner = _beside_the_real_table(
        lambda: capacity.CapacityMonitor(settings=lambda: {}).refresh(force=True))
    assert snap is not None and "WindowServer (resident)" in [g.label for g in _resident_rows(snap)], snap
    assert len(runner.calls) == 1, runner.calls


def test_collect_once_over_a_fixture_never_runs_ps() -> None:
    """The negative side for ``collect_once``: over a fixture table with no runner, ``ps`` is
    never called, so a replay or a test cannot list a real process of the machine."""
    runner = FakeRunner()
    saved = capacity.run_ps
    capacity.run_ps = runner  # type: ignore[assignment]
    try:
        snap = capacity.collect_once(table=StaticTable(_rows(), _host()), cpu_window=0, sleep=lambda _s: None)
    finally:
        capacity.run_ps = saved  # type: ignore[assignment]
    assert runner.calls == [] and not _resident_rows(snap), runner.calls


def test_collect_once_runs_ps_once_beside_the_real_table() -> None:
    """``collect_once`` with no runner follows the same rule: two passes, one ``ps`` call."""
    snap, runner = _beside_the_real_table(lambda: capacity.collect_once(cpu_window=0, sleep=lambda _s: None))
    assert _resident_rows(snap), snap
    assert len(runner.calls) == 1, runner.calls


def test_the_existing_renderer_shows_the_row_with_its_size() -> None:
    from cc_usage_widget import themes

    snap = _engine(FakeRunner()).sample()
    view = themes.capacity_view(snap)
    apps = [(row.left, row.right) for row in view.rows if row.group == "apps"]
    assert ("WindowServer (resident)", "3.0 GB") in apps, apps


# ---------------------------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------------------------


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
