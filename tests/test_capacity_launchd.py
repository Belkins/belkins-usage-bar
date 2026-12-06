"""Capacity, SPEC-CAPACITY 17.5: launchd's own list of its jobs decides an unknown origin.

A process whose parent is launchd and whose ``XPC_SERVICE_NAME`` gave no answer after three
reads used to be offered for Stop as a leftover of unknown origin. A launchd job that the
panel stops comes straight back (or worse, stays down: a sync agent, a local server some app
depends on). Now launchd is asked, read-only, at most once per pass:

===  ======================================================================  =========================================
 1   only the ``services`` block of ``launchctl print`` is read, pids only     test_the_print_parser_*, test_the_list_*
 2   three domains, absolute path, argv list, one bound; list for the GUI      test_launchd_job_pids_*, test_the_gui_*
 3   a failed, slow or garbage answer is unread, and nothing raises            test_a_failed_slow_or_garbage_*
 4   a listed pid is refused; an unlisted one is offered as before             test_a_job_*, test_one_launchd_*
 5   an unread list refuses as ``origin_unread``                               test_an_unread_list_*
 6   asked once per pass, never when no origin is unknown                      test_the_list_is_asked_*
 7   the fresh check before a signal asks again                                test_the_fresh_check_*
 8   no label reaches a returned value, a snapshot, a verdict or a line        test_no_label_*
 9   the real table asks the real launchd; a fixture only its own reader       test_the_monitor_*
===  ======================================================================  =========================================

The launchctl answers below are copies of real ``launchctl print`` and ``list`` output saved
on 5 December 2026, with the layout, the pid and status columns kept and every label replaced
by an invented one. Nothing here runs launchctl or signals anything: killers are recorders.

Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_capacity_launchd.py
"""

from __future__ import annotations

import os
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or signal from a test

from cc_usage_widget import capacity, capacity_stop, procs  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
NOW = 1_800_000_000.0
PANEL = 900
NODE = "/opt/node/bin/node"

# -- fixtures: real layouts, invented labels ----------------------------------------------------

_HEAD = (
    "{domain} = {{\n"
    "\ttype = {kind}\n"
    "\thandle = 501\n"
    "\tactive count = 812\n"
    "\tservice count = 503\n"
    "\tsecurity context = {{\n"
    "\t\tuid = 501\n"
    "\t\tasid = 100008\n"
    "\t}}\n"
    "\n"
)
_UNMANAGED = (
    "\tunmanaged processes = {\n"
    "\t\tcom.example.unmanaged.Helper .39553 = {\n"
    "\t\t\tactive count = 3\n"
    "\t\t\tdynamic endpoints = {\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t}\n"
    "\n"
    "\tendpoints = {\n"
    "\t\t\"com.example.endpoint\" = {\n"
    "\t\t\tport = 0xbfe1b\n"
    "\t\t}\n"
    "\t}\n"
    "\n"
    "\tdisabled services = {\n"
    "\t\t\"com.example.helper\" => enabled\n"
    "\t}\n"
    "}\n"
)
GUI_SERVICES = (
    "\t\t    1578      - \tcom.example.gui-00\n"
    "\t\t   44058   (pe) \tcom.example.gui-01\n"
    "\t\t    1092      - \tcom.example.gui-02\n"
    "\t\t   66677   (pe) \tcom.example.gui-03\n"
    "\t\t       0      2 \tcom.example.gui-04\n"
    "\t\t       0      - \tcom.example.gui-05\n"
)
USER_SERVICES = (
    "\t\t    8827      - \tcom.example.user-00\n"
    "\t\t    8767      - \tcom.example.user-01\n"
    "\t\t   92550   (pe) \tcom.example.user-02\n"
    "\t\t       0      - \tcom.example.user-04\n"
)
SYSTEM_SERVICES = (
    "\t\t     415      - \tcom.example.system-00\n"
    "\t\t   61600   (pe) \tcom.example.system-01\n"
    "\t\t       0      - \tcom.example.system-04\n"
)
LIST_OUTPUT = (
    "PID\tStatus\tLabel\n"
    "71728\t-9\tcom.example.list-00\n"
    "674\t0\tcom.example.list-01\n"
    "-\t0\tcom.example.list-03\n"
    "-\t-9\tcom.example.list-04\n"
)


def _print(domain: str, kind: str, services: str) -> str:
    return _HEAD.format(domain=domain, kind=kind) + "\tservices = {\n" + services + "\t}\n\n" + _UNMANAGED


GUI = _print(f"gui/{UID}", "Login", GUI_SERVICES)
USER = _print(f"user/{UID}", "User", USER_SERVICES)
SYSTEM = _print("system", "System", SYSTEM_SERVICES)
ALL_PIDS = frozenset({1578, 44058, 1092, 66677, 8827, 8767, 92550, 415, 61600})


class Runner:
    """A recording stand-in for ``launchctl``: answers by argv, raises where told to."""

    def __init__(self, answers: dict[str, Any] | None = None, *, delay: float = 0.0) -> None:
        self.answers = {"gui": GUI, "user": USER, "system": SYSTEM, "list": LIST_OUTPUT, **(answers or {})}
        self.calls: list[tuple[list[str], float]] = []
        self.delay = delay

    def __call__(self, argv: Sequence[str], timeout: float) -> str:
        self.calls.append((list(argv), float(timeout)))
        if self.delay:
            time.sleep(self.delay)
        what = argv[-1].split("/")[0] if argv[-1] != "list" else "list"
        answer = self.answers[what]
        if isinstance(answer, BaseException):
            raise answer
        return answer


# -- the parsers and the reader ----------------------------------------------------------------


def test_the_print_parser_reads_only_the_services_block_and_keeps_pids() -> None:
    """The services block is launchd's jobs; the unmanaged block is processes it merely tracks
    (an app's helpers), which must never be refused as jobs. A job not running (pid 0) is no
    process. What comes back is pids, and nothing else: a label can name a person's own tools."""
    got = procs.parse_launchctl_print(GUI)
    assert got == frozenset({1578, 44058, 1092, 66677}), got
    assert 39553 not in got and 0 not in got, got
    assert all(type(pid) is int for pid in got), got
    assert procs.parse_launchctl_print(SYSTEM) == frozenset({415, 61600})


def test_the_list_parser_skips_jobs_not_running() -> None:
    """``launchctl list`` prints ``-`` for a job that is not running: no pid, no process."""
    assert procs.parse_launchctl_list(LIST_OUTPUT) == frozenset({71728, 674})


def test_an_answer_with_no_job_row_or_a_row_short_of_its_columns_is_unread() -> None:
    """Fail closed (the wave-5 second reading, F1). On a real Mac every domain lists many jobs
    (measured 5 December 2026: 500, 88 and 424 rows in the three ``print`` answers, 588 in
    ``list``), so an answer with none is a read that went wrong, never "launchd runs nothing":
    taken as empty, a job missing from it would be offered for Stop. A row counts only with
    all three columns of a real one (the pid or a dash, the status, the label); a pid alone is
    not a row, and makes its domain unread. A services block whose jobs are all stopped (pid 0)
    still has rows, and reads as no running job."""
    assert procs.parse_launchctl_list("PID\tStatus\tLabel\n") is None
    assert procs.parse_launchctl_list("PID\tStatus\tLabel\n71728\n674\n") is None
    assert procs.parse_launchctl_list("PID\tStatus\tLabel\n71728\t-9\n") is None
    assert procs.parse_launchctl_list("PID\tStatus\tLabel\n71728\t-9\tcom.example.a\textra\n") is None
    # Three columns whose middle one is no status (a label where the status stands) is no row.
    assert procs.parse_launchctl_list("PID\tStatus\tLabel\n71728\tcom.example.a\tcom.example.b\n") is None
    assert procs.parse_launchctl_print(_print("user/1", "User", "")) is None
    assert procs.parse_launchctl_print(_print("user/1", "User", "\t\t    8827\n")) is None
    assert procs.parse_launchctl_print(_print("user/1", "User", "\t\t    8827      - \n")) is None
    # Every status shape measured on 5 December 2026 is a row: a dash, a code, a signal, a note.
    shapes = "".join(f"\t\t    {900 + n}  {status} \tcom.example.s-{n}\n"
                     for n, status in enumerate(("-", "0", "142", "-9", "(pe)", "(jt)")))
    assert procs.parse_launchctl_print(_print("user/1", "User", shapes)) == frozenset(range(900, 906))
    stopped = _print("user/1", "User", "\t\t       0      - \tcom.example.user-04\n")
    assert procs.parse_launchctl_print(stopped) == frozenset()


def test_a_failed_print_with_an_empty_list_never_turns_a_job_into_a_stop_offer() -> None:
    """The second reader's case, end to end: ``print gui/<uid>`` fails, the ``list`` that
    stands in for it answers with its header only, the job is in neither of the other two
    domains, and its environment cannot be read. Taken as an empty list, the job was an
    ordinary leftover and a Stop sent it SIGTERM. Now the list is unread, the candidate is
    refused as ``origin_unread``, and nothing is signalled."""
    start = int((NOW - 7200) * 1e6)
    for name, listed in (("header only", "PID\tStatus\tLabel\n"), ("pids only", "PID\tStatus\tLabel\n71728\n")):
        runner = Runner({"gui": OSError("exit 113"), "list": listed})
        assert procs.launchd_job_pids(runner, uid=UID) is None, name
        engine, _table = _engine({600: _proc()}, Jobs())
        engine._launchd_jobs = lambda r=runner: procs.launchd_job_pids(r, uid=UID)  # noqa: SLF001
        assert 600 not in _leftovers(engine), name
        sent: list[tuple[int, int]] = []
        result = capacity_stop.stop(600, start, judge=engine.judge, identity=engine.identity,
                                    killer=lambda p, s: sent.append((p, s)))
        assert (result.outcome, result.refusal, sent) == ("refused", "origin_unread", []), (name, result, sent)


def test_launchd_job_pids_asks_three_domains_by_absolute_path_inside_one_bound() -> None:
    """The user's GUI domain, the user's domain and the system domain, each a read-only
    ``print`` spawned by absolute path as an argv list: a relative ``launchctl`` would be
    whatever the PATH finds first. The three share the one bound (2.0 s by default)."""
    runner = Runner()
    got = procs.launchd_job_pids(runner, uid=UID)
    assert got == ALL_PIDS, got
    assert [argv for argv, _t in runner.calls] == [
        ["/bin/launchctl", "print", f"gui/{UID}"],
        ["/bin/launchctl", "print", f"user/{UID}"],
        ["/bin/launchctl", "print", "system"],
    ], runner.calls
    assert all(0 < limit <= 2.0 for _argv, limit in runner.calls), runner.calls


def test_the_gui_domain_falls_back_to_list_when_its_print_does_not_answer() -> None:
    """Where ``print gui/<uid>`` does not answer, ``list`` (the caller's own jobs) does."""
    runner = Runner({"gui": OSError("exit 113")})
    got = procs.launchd_job_pids(runner, uid=UID)
    assert got == frozenset({71728, 674, 8827, 8767, 92550, 415, 61600}), got
    assert ["/bin/launchctl", "list"] in [argv for argv, _t in runner.calls], runner.calls


def test_a_failed_slow_or_garbage_answer_is_unread_and_never_raises() -> None:
    """A list read in part would read a job missing from it as "not a job", and a leftover's
    Stop would reach it: any domain unread makes the whole list unread (``None``). Nothing
    raises: the reader runs on the worker and before every Stop."""
    cases: dict[str, Callable[[], Any]] = {
        "system fails": lambda: procs.launchd_job_pids(Runner({"system": OSError("exit 1")}), uid=UID),
        "user times out": lambda: procs.launchd_job_pids(
            Runner({"user": TimeoutError("bound")}), uid=UID),
        "gui and list both fail": lambda: procs.launchd_job_pids(
            Runner({"gui": OSError("x"), "list": OSError("y")}), uid=UID),
        "garbage": lambda: procs.launchd_job_pids(Runner({"system": "hello\nworld\n"}), uid=UID),
        "not text": lambda: procs.launchd_job_pids(Runner({"user": b"\x00\x01"}), uid=UID),
        "cut short": lambda: procs.launchd_job_pids(
            Runner({"system": _HEAD.format(domain="system", kind="System") + "\tservices = {\n\t\t 415 - \tx\n"}),
            uid=UID),
        "a word where a pid stands": lambda: procs.launchd_job_pids(
            Runner({"user": _print("user/1", "User", "\t\tabc      - \tcom.example.user-00\n")}), uid=UID),
        "broken runner": lambda: procs.launchd_job_pids(Runner({"gui": ValueError("?"), "list": KeyError("?")}),
                                                        uid=UID),
        # Three answers of 30 ms against a bound of 80 ms: the third ends past it.
        "slow past the bound": lambda: procs.launchd_job_pids(Runner(delay=0.03), uid=UID, timeout=0.08),
    }
    for name, call in cases.items():
        try:
            got = call()
        except Exception as exc:  # pragma: no cover - the assertion below names it
            raise AssertionError(f"{name}: raised {exc!r}") from exc
        assert got is None, (name, got)


# -- the engine ---------------------------------------------------------------------------------


def _host() -> HostSample:
    return HostSample(ram_total=48 * GIB, free=4 * GIB, purgeable=GIB, inactive=8 * GIB, file_backed=4 * GIB,
                      compressor_occupied=2 * GIB, compressor_stored=6 * GIB, swap_used=0, swap_total=0,
                      pressure=procs.PRESSURE_NORMAL, ncpu=8, cpu_idle_ticks=500, cpu_total_ticks=1000,
                      thermal="nominal", disk_free=100 * GIB, disk_total=500 * GIB)


def _proc(ppid: int = 1, env: dict[str, str] | None = None, **over: Any) -> dict[str, Any]:
    """A launchd-parented ``node`` of two hours and 50 MB, no terminal: a leftover candidate.
    ``env=None`` is an environment that cannot be read (the case 17.5 is about)."""
    row: dict[str, Any] = dict(ppid=ppid, uid=UID, ruid=UID, start_us=int((NOW - 7200) * 1e6),
                               footprint=50 * MIB, resident=20 * MIB, argv=("node", "/work/orbit/server.js"),
                               path=NODE, cwd="/work/orbit", env=env)
    row.update(over)
    return row


def _panel() -> dict[str, Any]:
    return _proc(ppid=50, env={"XPC_SERVICE_NAME": "0"}, argv=("python3", "-m", "cc_usage_widget"),
                 path="/opt/python/bin/python3")


class Jobs:
    """A recording stand-in for ``procs.launchd_job_pids``."""

    def __init__(self, answer: Any = frozenset()) -> None:
        self.answer = answer
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _engine(rows: dict[int, dict[str, Any]], jobs: Jobs | None) -> tuple[capacity.CapacityEngine, StaticTable]:
    table = StaticTable({PANEL: _panel(), **rows}, _host())
    engine = capacity.CapacityEngine(table, clock=lambda: NOW, self_pid=PANEL, folder_stat=lambda _p: None,
                                     sleep=lambda _s: None, launchd_jobs=jobs)
    return engine, table


def _leftovers(engine: capacity.CapacityEngine) -> dict[int, capacity.Leftover]:
    return {left.pid: left for left in engine.sample((), {}).leftovers}


def test_a_job_whose_environment_cannot_be_read_and_that_launchd_lists_is_refused() -> None:
    """The case 17.5 closes: no ``XPC_SERVICE_NAME`` after three reads, and launchd lists the
    pid among its jobs. It is a job, and is neither listed nor stoppable."""
    jobs = Jobs(frozenset({600, 4242}))
    engine, _table = _engine({600: _proc()}, jobs)
    assert 600 not in _leftovers(engine)
    verdict = engine.judge(600, int((NOW - 7200) * 1e6))
    assert (verdict.stoppable, verdict.refusal) == (False, "launchd_job"), verdict


def test_one_launchd_does_not_list_is_offered_as_before() -> None:
    """launchd answered and does not know the pid: it is no job of launchd's, and the row is
    what it was before this rule, a leftover of unknown origin."""
    engine, _table = _engine({600: _proc()}, Jobs(frozenset({4242})))
    left = _leftovers(engine)
    assert 600 in left and left[600].evidence == "origin unknown", left
    assert engine.judge(600, int((NOW - 7200) * 1e6)).stoppable


def test_an_unread_list_refuses_as_origin_unread_and_never_raises() -> None:
    """Unknown is never offered: when launchd's list could not be read (no answer, a broken
    reader, an answer that is not a set of pids), the candidate is refused with
    ``origin_unread`` and its own words, and a Stop sends nothing."""
    start = int((NOW - 7200) * 1e6)
    for name, answer in (("unread", None), ("raised", OSError("boom")), ("labels", frozenset({"com.example.x"})),
                         ("a list", [600])):
        engine, _table = _engine({600: _proc()}, Jobs(answer))
        assert 600 not in _leftovers(engine), name
        assert engine.judge(600, start).refusal == "origin_unread", (name, engine.judge(600, start))
        sent: list[tuple[int, int]] = []
        result = capacity_stop.stop(600, start, judge=engine.judge, killer=lambda p, s: sent.append((p, s)))
        assert (result.outcome, result.refusal, sent) == ("refused", "origin_unread", []), (name, result)
        assert "its origin could not be read" in result.message.lower(), result.message


def test_the_list_is_asked_once_per_pass_and_never_when_no_origin_is_unknown() -> None:
    """launchd is asked at most once per pass, however many candidates need it, and not at all
    when none does: a candidate with a job label or an interactive answer, or one the never
    row refuses for another reason first, costs no call."""
    many = {pid: _proc() for pid in (600, 601, 602, 603)}
    jobs = Jobs(frozenset({602}))
    engine, _table = _engine(many, jobs)
    left = _leftovers(engine)
    assert jobs.calls == 1, jobs.calls
    assert set(left) == {600, 601, 603}, left
    engine.sample((), {})
    assert jobs.calls == 2, f"a second pass asks again, once: {jobs.calls}"
    known = {600: _proc(env={"XPC_SERVICE_NAME": "0"}), 601: _proc(env={"XPC_SERVICE_NAME": "com.example.agent"}),
             602: _proc(env=None, ppid=PANEL), 603: _proc(env=None, path="/opt/tools/bin/orbitd",
                                                          argv=("/opt/tools/bin/orbitd",))}
    quiet = Jobs(frozenset())
    engine, _table = _engine(known, quiet)
    _leftovers(engine)
    for pid in known:
        engine.judge(pid, int((NOW - 7200) * 1e6))
    assert quiet.calls == 0, quiet.calls


def test_the_fresh_check_before_a_signal_asks_launchd_again() -> None:
    """The check a Stop makes after the person answered reads the never row again, launchd's
    list included: a pass that offered the process proves nothing about now (trap 2.2)."""
    start = int((NOW - 7200) * 1e6)
    jobs = Jobs(frozenset())
    engine, _table = _engine({600: _proc()}, jobs)
    assert 600 in _leftovers(engine)
    for answer, code in ((frozenset({600}), "launchd_job"), (None, "origin_unread")):
        jobs.answer = answer
        before = jobs.calls
        sent: list[tuple[int, int]] = []
        result = capacity_stop.force_stop(600, start, judge=engine.judge, identity=lambda _p: start,
                                          killer=lambda p, s: sent.append((p, s)))
        assert (result.outcome, result.refusal, sent) == ("refused", code, []), result
        assert jobs.calls == before + 1, (jobs.calls, before)


def test_no_label_reaches_a_returned_value_a_snapshot_a_verdict_or_a_line() -> None:
    """Labels name a person's own agents and tools (trap 2.9): the reader returns pids, and no
    snapshot, verdict, stop result or diagnostics line carries a label."""
    got = procs.launchd_job_pids(Runner(), uid=UID)
    assert got is not None and all(type(pid) is int for pid in got), got
    assert "example" not in repr(got)
    start = int((NOW - 7200) * 1e6)
    table = StaticTable({PANEL: _panel(), 600: _proc(), 1578: _proc()}, _host())
    monitor = capacity.CapacityMonitor(settings=dict, table=table,
                                       launchd_jobs=lambda: procs.launchd_job_pids(Runner(), uid=UID))
    snap = monitor.refresh((), force=True)
    words = [repr(snap), repr(monitor.judge(600, start)), repr(monitor.judge(1578, start)),
             *monitor.diagnostics(),
             repr(capacity_stop.stop(1578, start, judge=monitor.judge, killer=lambda p, s: None))]
    assert monitor.judge(1578, start).refusal == "launchd_job"
    assert not any("example" in word for word in words), [w for w in words if "example" in w]


def test_the_monitor_and_collect_once_ask_launchd_only_beside_the_real_table() -> None:
    """The real process table asks the real launchd; a fixture or a replay never reaches the
    machine, and asks only the reader it is given."""
    fixture = StaticTable({PANEL: _panel()}, _host())
    monitor = capacity.CapacityMonitor(settings=dict, table=fixture)
    assert monitor._engine._launchd_jobs is None  # noqa: SLF001
    jobs = Jobs()
    given = capacity.CapacityMonitor(settings=dict, table=fixture, launchd_jobs=jobs)
    assert given._engine._launchd_jobs is jobs  # noqa: SLF001
    live = procs.default_table()
    if live is not None:
        real = capacity.CapacityMonitor(settings=dict, table=live, foreign_runner=lambda a, t: "",
                                        system_big_runner=lambda a, t: "")
        assert real._engine._launchd_jobs is procs.launchd_job_pids  # noqa: SLF001
    asked = Jobs(frozenset({600}))
    snap = capacity.collect_once((), {}, table=StaticTable({PANEL: _panel(), 600: _proc()}, _host()),
                                 sleep=lambda _s: None, self_pid=PANEL, launchd_jobs=asked)
    assert asked.calls == 2 and 600 not in {left.pid for left in snap.leftovers}, (asked.calls, snap.leftovers)


def test_an_engine_beside_the_real_table_asks_launchd_without_being_told() -> None:
    """17.5 must not rest on every caller remembering to hand the reader over: the command
    line's stop built its engine without one, so a process the list refused could still be
    stopped by its token (the wave-5 review). Beside the real process table the real reader is
    the engine's own default; over a fixture nothing is asked unless a reader is given."""
    fixture = capacity.CapacityEngine(StaticTable({PANEL: _panel()}, _host()), self_pid=PANEL)
    assert fixture._launchd_jobs is None  # noqa: SLF001
    live = procs.default_table()
    if live is not None:
        assert capacity.CapacityEngine(live, self_pid=0)._launchd_jobs is procs.launchd_job_pids  # noqa: SLF001
    # The rule end to end: a table that reads live processes, no reader given, an unread list.
    saved = capacity.reads_live_processes, capacity.launchd_job_pids
    unread = Jobs(None)
    capacity.reads_live_processes = lambda table: True  # type: ignore[assignment]
    capacity.launchd_job_pids = unread  # type: ignore[assignment]
    try:
        table = StaticTable({PANEL: _panel(), 600: _proc()}, _host())
        engine = capacity.CapacityEngine(table, clock=lambda: NOW, self_pid=PANEL, folder_stat=lambda _p: None,
                                         sleep=lambda _s: None)
        assert 600 not in _leftovers(engine), "an unread origin was offered"
        verdict = engine.judge(600, int((NOW - 7200) * 1e6))
        assert verdict.refusal == "origin_unread" and unread.calls >= 1, (verdict, unread.calls)
    finally:
        capacity.reads_live_processes, capacity.launchd_job_pids = saved  # type: ignore[assignment]


# ---------------------------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover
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
        print("ERROR: tests never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
