"""Capacity, the Stop slice's engine: leftovers, the never row, stop states and the figure.

``SPEC-CAPACITY.md`` section 12 is the brief; 4.5 and 4.10 are the design, traps 2.2, 2.3,
2.6 and 2.9 the ways the obvious version goes wrong. This module pins:

===  =====================================================================  ==========================================
 1   each never-row code holds alone, and the row is read in its order      test_each_refusal_*, test_the_never_row_*
 2   the never row wins over every class                                    test_the_never_row_wins_over_every_class
 3   E9, E10, E11 as they were measured                                     test_e9_*, test_e10_*, test_e11_*
 4   proven needs memory across passes; detached is never proven            test_proven_*, test_detached_*
 5   likely, big (with its latch), listed, and their evidence phrases       test_likely_*, test_big_*, test_listed_*
 6   what the engine remembers is pruned and read sparingly                 test_ten_thousand_*, test_a_pass_reads_*
 7   stop states, and judge as a fresh read                                 test_stop_states_*, test_judge_*
 8   no argv, folder, environment value or path reaches a leftover          test_a_canary_*
 9   the figure is the lowest reading of the last 180 s                     test_the_figure_*
===  =====================================================================  ==========================================

Fixtures are :class:`~cc_usage_widget.procs.StaticTable` rows with synthetic names and pids.
Nothing here signals anything: the engine only reads, and no test calls a stop. Design numbers
(600 s, 1 GB, 90 %, 5.0 s, 180 s) are literals here, never read from the module under test.
Clock times in evidence phrases are read under ``TZ=UTC``.

Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_capacity_leftovers.py
"""

from __future__ import annotations

import os
import re
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, procs  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CANARY = "CAPACITY_CANARY_3K8_do_not_leak"
CLAUDE = "/work/tools/claude/versions/2.1.336"
NODE = "/opt/node/bin/node"
JAVA = "/opt/jdk/bin/java"
TTY = 0x10000003
NOW = 1_800_000_000.0
"""08:00 UTC."""
PANEL = 900


def _host(**over: Any) -> HostSample:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB,
        free=1 * GIB,
        purgeable=1 * GIB,
        inactive=12 * GIB,
        file_backed=5 * GIB,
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


def _row(ppid: int, mb: float, argv: tuple[str, ...], path: str, *, age: float = 7200.0, **over: Any) -> dict[str, Any]:
    """A process of the user's, ``age`` seconds old at :data:`NOW`."""
    row: dict[str, Any] = dict(
        ppid=ppid,
        uid=UID,
        ruid=UID,
        start_us=int((NOW - age) * 1e6),
        footprint=int(mb * MIB),
        resident=int(mb * MIB) // 2,
        argv=argv,
        path=path,
        cwd="/work/orbit",
    )
    row.update(over)
    return row


def _left(**over: Any) -> dict[str, Any]:
    """The stoppable base: a launchd-parented ``node`` of two hours and 50 MB, started from a
    session (``XPC_SERVICE_NAME`` 0), no terminal, its folder still there. Listed."""
    base = dict(env={"XPC_SERVICE_NAME": "0"})
    base.update(over)
    argv = base.pop("argv", ("node", "/work/orbit/server.js"))
    path = base.pop("path", NODE)
    ppid = base.pop("ppid", 1)
    mb = base.pop("mb", 50)
    return _row(ppid, mb, argv, path, **base)


def _panel() -> dict[str, Any]:
    return _row(50, 120, ("python3", "-m", "cc_usage_widget"), "/opt/python/bin/python3")


class Folders:
    """``os.stat`` for the engine: ``gone`` paths raise FileNotFoundError, ``denied`` ones
    PermissionError, the rest exist. No real folder is looked at."""

    def __init__(self, gone: tuple[str, ...] = (), denied: tuple[str, ...] = ()) -> None:
        self.gone, self.denied = set(gone), set(denied)

    def __call__(self, path: str) -> None:
        if path in self.gone:
            raise FileNotFoundError(2, "No such file or directory")
        if path in self.denied:
            raise PermissionError(1, "Operation not permitted")


class Counting(StaticTable):
    """Records every environment and working-directory read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.env_reads: list[tuple[int, str]] = []
        self.cwd_reads: list[int] = []

    def env_value(self, pid: int, key: str) -> str | None:
        self.env_reads.append((pid, key))
        return super().env_value(pid, key)

    def cwd(self, pid: int) -> str | None:
        self.cwd_reads.append(pid)
        return super().cwd(pid)


class Mac:
    """A process table that changes between passes, with an injected clock and folders."""

    def __init__(self, rows: dict[int, dict[str, Any]], *, folders: Folders | None = None, panel: int = PANEL, host: HostSample | None = None) -> None:
        self.t = NOW
        self.rows = rows
        self.host = host or _host()
        self.table = Counting({}, None)
        self.table.host = lambda: self.host  # type: ignore[method-assign]
        self.folders = folders or Folders()
        self.slept: list[float] = []
        self.engine = capacity.CapacityEngine(self.table, clock=lambda: self.t, self_pid=panel, folder_stat=self.folders,
                                              sleep=self.slept.append)
        self.sessions: list[Any] = []
        self.sync()

    def sync(self) -> None:
        self.table._procs = {int(pid): dict(row) for pid, row in self.rows.items()}  # noqa: SLF001

    def step(self, seconds: float = 10.0) -> capacity.CapacitySnapshot:
        self.t += seconds
        self.sync()
        return self.engine.sample(self.sessions, {"capacity_reserve_gb": 4, "capacity_notify_left": 2})

    def judge(self, pid: int, start_us: int | None = None) -> capacity.Verdict:
        self.sync()
        return self.engine.judge(pid, self.rows[pid]["start_us"] if start_us is None else start_us)

    def by_pid(self, snap: capacity.CapacitySnapshot) -> dict[int, capacity.Leftover]:
        return {left.pid: left for left in snap.leftovers}


def _utc(func: Callable[[], None]) -> None:
    """Run *func* with the local zone set to UTC, so ``HH:MM`` in an evidence phrase is a literal."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        func()
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


# ---------------------------------------------------------------------------
# The never row (SPEC 12.3)
# ---------------------------------------------------------------------------


def _alone() -> dict[str, tuple[dict[int, dict[str, Any]], int, int | None, list[Any]]]:
    """For each code: a table in which ONLY that code holds for pid 600, the start time to ask
    with (``None`` = the row's own), and the fleet rows of the pass before. Each differs from
    the stoppable base by one property."""
    panel = {PANEL: _panel()}
    cases: dict[str, tuple[dict[int, dict[str, Any]], int, int | None, list[Any]]] = {
        "gone": ({**panel}, 600, int(NOW * 1e6), []),
        "changed": ({**panel, 600: _left()}, 600, int((NOW - 7200) * 1e6) + 1, []),
        "not_mine": ({**panel, 600: _left(uid=UID + 1, ruid=UID + 1)}, 600, None, []),
        "pid1": ({**panel, 1: _left()}, 1, None, []),
        "panel": ({PANEL: _left()}, PANEL, None, []),
        "session_root": ({**panel, 600: _left(argv=("claude",), path=CLAUDE)}, 600, None, []),
        "launchd_job": ({**panel, 600: _left(env={"XPC_SERVICE_NAME": "com.example.orbit-agent"})}, 600, None, []),
        "terminal": ({**panel, 600: _left(tdev=TTY)}, 600, None, []),
        "shared_daemon": ({**panel, 600: _left(argv=("node", "/opt/watchman/bin/watchman"))}, 600, None, []),
        "app_main": ({**panel, 600: _left(argv=("node",), path="/Applications/Orbit.app/Contents/MacOS/node")}, 600, None, []),
        "has_parent": ({**panel, 500: _row(50, 10, ("/bin/zsh",), "/bin/zsh"), 600: _left(ppid=500)}, 600, None, []),
        "not_dev_tool": ({**panel, 600: _left(argv=("/opt/tools/bin/orbitd",), path="/opt/tools/bin/orbitd")}, 600, None, []),
        "in_use_below": ({**panel, 600: _left(), 601: _row(600, 400, ("claude", "-p"), CLAUDE)}, 600, None, []),
    }
    return cases


def test_the_base_fixture_is_stoppable_so_each_refusal_below_is_its_own() -> None:
    mac = Mac({PANEL: _panel(), 600: _left()})
    snap = mac.step(0)
    assert [(l.pid, l.klass, l.evidence) for l in snap.leftovers] == [(600, "listed", "detached, 2 h")], snap.leftovers
    verdict = mac.judge(600)
    assert verdict.stoppable and verdict.refusal == "" and verdict.klass == "listed", verdict


def test_each_refusal_holds_alone_and_is_the_answer() -> None:
    """SPEC 12.3: one fixture per code in which only that code holds. The verdict names it,
    and the pass that would draw a row lists nothing for that pid."""
    cases = _alone()
    assert tuple(cases) == ("gone", "changed", "not_mine", "pid1", "panel", "session_root", "launchd_job",
                            "terminal", "shared_daemon", "app_main", "has_parent", "not_dev_tool",
                            "in_use_below")  # fmt: skip
    for code, (rows, pid, start, sessions) in cases.items():
        mac = Mac(rows)
        mac.sessions = sessions
        snap = mac.step(0)
        start_us = start if start is not None else rows[pid]["start_us"]
        if pid in rows and rows[pid]["start_us"] == start_us:  # for "changed" the row is another identity
            assert pid not in mac.by_pid(snap), (code, snap.leftovers)
        mac.sync()
        verdict = mac.engine.judge(pid, start_us)
        assert (verdict.stoppable, verdict.refusal) == (False, code), (code, verdict)
        assert verdict.klass == "" and verdict.members == () and verdict.footprint == 0, (code, verdict)


def test_a_framework_python_is_a_developer_tool_not_an_app() -> None:
    """A framework build of Python (Homebrew's, python.org's) runs every script as
    ``…/Python.framework/Versions/3.x/Resources/Python.app/Contents/MacOS/Python``. The stub is
    an interpreter like any other: a script it left behind is a leftover, and "It is an app:
    quit it from the app" would be the wrong answer about it. An app's own executable is still
    never offered, whatever it is called."""
    stub = "/opt/tools/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python"
    mac = Mac({PANEL: _panel(), 600: _left(argv=("Python", "/work/orbit/serve.py"), path=stub)})
    snap = mac.step(0)
    assert [(l.pid, l.label, l.klass) for l in snap.leftovers] == [(600, "Python serve.py", "listed")], snap.leftovers
    assert mac.judge(600).stoppable and mac.judge(600).refusal == "", mac.judge(600)
    app = Mac({PANEL: _panel(), 600: _left(argv=("node", "/work/orbit/serve.js"), path="/Applications/Orbit.app/Contents/MacOS/node")})
    assert app.step(0).leftovers == () and app.judge(600).refusal == "app_main", app.judge(600)


def test_a_tree_with_something_in_use_under_it_is_never_a_leftover() -> None:
    """A force stop ends the whole tree, so the never row has to hold for the tree and not only
    for its top. A detached runner with ``claude -p`` workers under it passed every check on
    the root, was big by the size of those workers, got a Stop pill, and its Force stop would
    have ended live sessions. Anything in use under the root (a session, a terminal, a shared
    daemon, however deep) takes the whole tree out: not listed, not stoppable. A runner's own
    headless browsers do not: they are what a leftover tree is made of (E9)."""
    browser = "/opt/pw/Chromium.app/Contents/MacOS/Chromium"

    def tree(under: dict[int, dict[str, Any]] | None = None) -> dict[int, dict[str, Any]]:
        return {PANEL: _panel(), 600: _left(mb=300), 601: _row(600, 200, ("node", "/work/orbit/worker.js"), NODE),
                **(under or {})}

    in_use = {
        "a claude -p worker the fleet did not list": ({610: _row(601, 500, ("claude", "-p"), CLAUDE)}, []),
        "a session the fleet lists, whatever it looks like": (
            {610: _row(600, 500, ("node", "/opt/agent/cli.js"), NODE)},
            [SimpleNamespace(pid=610, name="orbit-7c", status="busy", cwd="/work/orbit")],
        ),
        "a shell on a terminal, three levels down": (
            {610: _row(601, 5, ("node", "/work/orbit/pty-host.js"), NODE), 611: _row(610, 2, ("/bin/zsh",), "/bin/zsh", tdev=TTY)}, []),
        "a shared daemon": ({610: _row(600, 900, (JAVA, "org.gradle.launcher.daemon.bootstrap.GradleDaemon"), JAVA)}, []),
    }
    for name, (under, sessions) in in_use.items():
        mac = Mac(tree(under))
        mac.sessions = sessions
        snap = mac.step(0)
        assert 600 not in mac.by_pid(snap), (name, snap.leftovers)
        verdict = mac.judge(600)
        assert (verdict.stoppable, verdict.refusal, verdict.members) == (False, "in_use_below", ()), (name, verdict)
        # judge() says so on a fresh read too, with no pass behind it but the fleet's roots.
        fresh = Mac(tree(under))
        fresh.engine._roots = frozenset((int(s.pid), fresh.rows[int(s.pid)]["start_us"]) for s in sessions)  # noqa: SLF001
        assert fresh.judge(600).refusal == "in_use_below", (name, fresh.judge(600))

    # What does not count: the runner's own children and its headless browsers ...
    plain = Mac(tree({610: _row(601, 150, (browser, "--headless"), browser), 611: _row(601, 150, (browser, "--headless"), browser)}))
    snap = plain.step(0)
    assert [(l.pid, l.procs) for l in snap.leftovers] == [(600, 4)], snap.leftovers
    assert [pid for pid, _start in plain.judge(600).members] == [600, 601, 610, 611], plain.judge(600)
    # ... and something in use that is NOT under it: a session beside it, a terminal elsewhere.
    beside = Mac({**tree(), 700: _row(50, 500, ("claude",), CLAUDE), 701: _row(700, 5, ("/bin/zsh",), "/bin/zsh", tdev=TTY)})
    assert [l.pid for l in beside.step(0).leftovers] == [600], "a session beside the tree took it out"
    assert beside.judge(600).stoppable, beside.judge(600)
    # It appears between the row and the click: the fresh verdict refuses what the pass listed.
    late = Mac(tree())
    assert [l.pid for l in late.step(0).leftovers] == [600]
    late.rows[610] = _row(601, 500, ("claude", "-p"), CLAUDE)
    assert late.judge(600).refusal == "in_use_below", late.judge(600)


def test_a_tree_holding_live_codex_or_gemini_work_is_never_a_leftover() -> None:
    """Found by Codex on 5 Dec 2026 and confirmed by a fixture run of this engine: the never row
    knew Claude Code, terminals and shared daemons only, so a detached Codex run got a Stop pill
    whose Force stop would have ended live Codex work. The leftover rules now follow app Quit's
    (SPEC 16.5): a Codex or Gemini command-line session is a session wherever it sits, the root
    included; the codex inside an app bundle only while it runs a process of its own."""
    codex_cli = "/opt/homebrew/bin/codex"
    codex_app = "/Applications/Codex.app/Contents/Resources/codex"
    codex_js = "/opt/node/lib/node_modules/@openai/codex/bin/codex.js"
    gemini_js = "/opt/node/lib/node_modules/@google/gemini-cli/bundle/gemini.js"

    def tree(under: dict[int, dict[str, Any]] | None = None, **root: Any) -> dict[int, dict[str, Any]]:
        return {PANEL: _panel(), 600: _left(mb=300, **root),
                601: _row(600, 200, ("node", "/work/orbit/worker.js"), NODE), **(under or {})}

    below = {
        "a codex CLI under the runner": {610: _row(601, 400, ("codex", "exec", "fix the build"), codex_cli)},
        "node running codex.js under the runner": {610: _row(601, 400, ("node", codex_js, "exec"), NODE)},
        "an app's codex that runs a shell": {
            610: _row(601, 300, ("codex", "app-server"), codex_app), 611: _row(610, 5, ("/bin/zsh", "-c", "pytest"), "/bin/zsh")},
        "a gemini CLI under the runner": {610: _row(601, 300, ("node", gemini_js), NODE)},
    }
    for name, under in below.items():
        mac = Mac(tree(under))
        snap = mac.step(0)
        assert 600 not in mac.by_pid(snap), (name, snap.leftovers)
        verdict = mac.judge(600)
        assert (verdict.stoppable, verdict.refusal) == (False, "in_use_below"), (name, verdict)
    # The npm wrapper at the root itself: a session's root, never a leftover.
    wrapper = Mac(tree(argv=("node", codex_js, "exec", "--full-auto")))
    assert 600 not in wrapper.by_pid(wrapper.step(0))
    assert wrapper.judge(600).refusal == "session_root", wrapper.judge(600)
    # An app's codex that runs nothing of its own is that app's idle engine: the tree stays a leftover.
    idle = Mac(tree({610: _row(601, 300, ("codex", "app-server"), codex_app)}))
    assert [l.pid for l in idle.step(0).leftovers] == [600], "an idle app engine took the tree out"
    assert idle.judge(600).stoppable, idle.judge(600)


def test_the_one_gigabyte_line_is_held_for_every_class() -> None:
    """``Leftover.heavy`` is what the notification keys on (SPEC 12.8): 1 GB or more, held
    while the tree keeps 90% of that. It was the big class's own latch only, so a proven tree
    swinging between 1,000 and 1,050 MB dropped out of the notification's condition and
    notified again on every swing. Proven, likely, big: the same line, the same hold."""

    def swing(mac: Mac, sizes: tuple[float, ...]) -> list[tuple[str, bool]]:
        out = []
        for mb in sizes:
            mac.rows[600]["footprint"] = int(mb * MIB)
            left = mac.by_pid(mac.step()).get(600)
            out.append((left.klass, left.heavy))
        return out

    big = Mac({PANEL: _panel(), 600: _left(mb=10)})
    assert swing(big, (1000, 1050, 1000, 950, 922, 921, 1000, 1024)) == [
        ("listed", False), ("big", True), ("big", True), ("big", True), ("big", True),
        ("listed", False), ("listed", False), ("big", True)]  # fmt: skip
    likely = Mac({PANEL: _panel(), 600: _left(mb=10, age=1200, cwd="/work/gone")}, folders=Folders(gone=("/work/gone",)))
    assert swing(likely, (1050, 1000, 900)) == [("likely", True), ("likely", True), ("likely", False)]

    def proven() -> Mac:
        mac = _session_mac()
        mac.step(0)
        del mac.rows[100]
        mac.rows[101]["ppid"] = 1
        mac.sessions = []
        return mac

    def body() -> None:
        mac = proven()
        sizes = []
        for mb in (1050, 1000, 950, 900):  # the tree: 101 and its 40 MB child 102
            mac.rows[101]["footprint"] = int((mb - 40) * MIB)
            left = mac.by_pid(mac.step())[101]
            sizes.append((left.klass, left.heavy))
        assert sizes == [("proven", True), ("proven", True), ("proven", True), ("proven", False)], sizes

    _utc(body)


def test_an_origin_that_could_not_be_read_is_read_again_before_it_is_believed() -> None:
    """``XPC_SERVICE_NAME`` gives no answer both when a process has none and when the read
    itself failed for a moment. Believed after one read, a launchd job whose read failed was
    offered as a leftover. Where the never row decides, no answer is read twice more, 50 ms
    apart, and all three reads are done before the answer is used: the very first pass
    neither lists the job nor could a command, which judges and signals in the same instant,
    signal it. A label or an interactive answer is final at once. Attribution's own question
    about every launchd-parented tree's top still costs one read."""

    def mac_with(answers: list[Any]) -> Mac:
        class Flaky(Counting):
            def env_value(self, pid: int, key: str) -> str | None:
                if pid == 600:
                    self.env_reads.append((pid, key))
                    return answers.pop(0) if len(answers) > 1 else answers[0]
                return super().env_value(pid, key)  # Counting records the read

        mac = Mac({PANEL: _panel(), 600: _left(env=None), 610: _left(env=None), 620: _left(),
                   630: _left(argv=("/opt/tools/bin/orbitd",), path="/opt/tools/bin/orbitd", env=None)})
        mac.table = Flaky({}, None)
        mac.table.host = lambda: mac.host  # type: ignore[method-assign]
        mac.engine._table = mac.table  # noqa: SLF001
        return mac

    # The label comes on the second read, and on the third: refused on the first pass either way.
    for answers, reads_of_600 in (([None, "com.example.orbit-agent"], 2), ([None, None, "com.example.orbit-agent"], 3)):
        mac = mac_with(list(answers))
        first = mac.step(0)
        assert 600 not in mac.by_pid(first), f"a job whose first read failed was listed ({answers})"
        assert mac.judge(600).refusal == "launchd_job", mac.judge(600)  # the same instant, as a command does
        assert mac.by_pid(first)[610].evidence == "origin unknown", first.leftovers
        for _ in range(6):
            mac.step()
        reads = [pid for pid, _key in mac.table.env_reads]
        assert reads.count(600) == reads_of_600, (answers, reads.count(600))
        assert reads.count(610) == 3, f"an unknown origin was read {reads.count(610)} times, not three"
        assert reads.count(620) == 1, "an interactive answer is final at once"
        assert reads.count(630) == 1, "a process the never row does not decide on is asked once"
        assert mac.slept == [0.05] * (reads_of_600 - 1 + 2), mac.slept
    # No answer at all, three times: believed, and listed as what it is.
    never = mac_with([None])
    assert never.by_pid(never.step(0))[600].evidence == "origin unknown"


def test_a_member_whose_usage_could_not_be_read_is_still_looked_at() -> None:
    """A pass keeps a row only for a process whose usage it could read. A ``claude -p`` worker
    under a detached runner whose usage read fails for one pass had no row, so no fact, and
    the tree was listed for that pass (and could notify) although a stop would be refused."""

    class NoUsage(Counting):
        def usage(self, pid: int) -> Any:
            return None if pid == 610 else super().usage(pid)

    mac = Mac({PANEL: _panel(), 600: _left(mb=300), 601: _row(600, 200, ("node", "/work/orbit/worker.js"), NODE),
               610: _row(601, 500, ("claude", "-p"), CLAUDE)})
    mac.table = NoUsage({}, None)
    mac.table.host = lambda: mac.host  # type: ignore[method-assign]
    mac.engine._table = mac.table  # noqa: SLF001
    assert mac.step(0).leftovers == (), "a session whose usage could not be read went unseen"
    assert mac.judge(600).refusal == "in_use_below", mac.judge(600)


def test_the_never_row_is_read_in_its_order() -> None:
    """When several codes hold, the person reads the first of ``REFUSALS``."""
    pairs = {
        # (the fixture's changes, the code that must win)
        "not_mine before terminal and job": (dict(uid=UID + 1, ruid=UID + 1, tdev=TTY, env={"XPC_SERVICE_NAME": "com.example.x"}), "not_mine"),
        "session_root before terminal": (dict(argv=("claude",), path=CLAUDE, tdev=TTY), "session_root"),
        "launchd_job before terminal": (dict(env={"XPC_SERVICE_NAME": "com.example.x"}, tdev=TTY), "launchd_job"),
        "terminal before shared_daemon": (dict(tdev=TTY, argv=("node", "/opt/watchman/bin/watchman")), "terminal"),
        "shared_daemon before app_main": (dict(argv=("tmux",), path="/Applications/Orbit.app/Contents/MacOS/tmux"), "shared_daemon"),
        "app_main before not_dev_tool": (dict(argv=("orbitd",), path="/Applications/Orbit.app/Contents/MacOS/orbitd"), "app_main"),
        "has_parent before not_dev_tool": (dict(ppid=500, argv=("/opt/tools/bin/orbitd",), path="/opt/tools/bin/orbitd"), "has_parent"),
        "terminal before has_parent": (dict(ppid=500, tdev=TTY), "terminal"),
        # Each half of "mine": the effective user is mine but the real one is not, and back.
        "not_mine by the real user": (dict(ruid=UID + 1), "not_mine"),
        "not_mine by the effective user": (dict(uid=UID + 1, ruid=UID), "not_mine"),
        # The job label is read only for a launchd-parented process: a parented one is has_parent.
        "a job label on a parented process": (dict(ppid=500, env={"XPC_SERVICE_NAME": "com.example.x"}), "has_parent"),
    }
    for name, (change, code) in pairs.items():
        mac = Mac({PANEL: _panel(), 500: _row(50, 10, ("/bin/zsh",), "/bin/zsh"), 600: _left(**change)})
        mac.step(0)
        assert mac.judge(600).refusal == code, (name, mac.judge(600))
    # The panel before a session root: a claude that is this panel's ancestor.
    mac = Mac({600: _left(argv=("claude",), path=CLAUDE), PANEL: _row(600, 120, ("python3",), "/opt/python/bin/python3")})
    mac.step(0)
    assert mac.judge(600).refusal == "panel", mac.judge(600)


def test_the_panel_its_ancestors_and_its_descendants_are_refused() -> None:
    """The panel can be started by a launchd-parented developer process (a script, a runner):
    that process is the panel's ancestor and must never be offered. A child of the panel is
    refused as the panel's, before "has a parent"."""
    rows = {
        800: _left(),  # launchd-parented node, interactive: everything else would list it
        PANEL: _row(800, 120, ("python3",), "/opt/python/bin/python3"),
        901: _row(PANEL, 20, ("node", "/opt/x/helper.js"), NODE),
        902: _row(901, 20, ("node", "/opt/x/worker.js"), NODE),
    }
    mac = Mac(rows)
    snap = mac.step(0)
    assert snap.leftovers == (), snap.leftovers
    assert [mac.judge(pid).refusal for pid in (800, PANEL, 901, 902)] == ["panel"] * 4
    # A panel pid of 0 (a CLI with no panel running) names no panel: launchd is not "the panel's".
    launchd = _row(0, 40, ("/sbin/launchd",), "/sbin/launchd", uid=0, ruid=0)
    for panel in (0, 1):
        alone = Mac({1: dict(launchd), 600: _left()}, panel=panel)
        assert [l.pid for l in alone.step(0).leftovers] == [600], panel
        assert alone.judge(600).stoppable, (panel, alone.judge(600))


def test_a_session_root_is_one_the_fleet_named_or_an_outer_claude() -> None:
    """A root the last pass took from the fleet's rows is refused even when it does not look
    like Claude Code (a desktop-app session, SPEC 4.4); an outer ``claude`` is refused on a
    fresh read with no pass behind it (the CLI)."""
    rows = {PANEL: _panel(), 300: _left(argv=("node", "/opt/agent/main.js")), 600: _left(argv=("claude", "-p"), path=CLAUDE)}
    mac = Mac(rows)
    mac.sessions = [SimpleNamespace(pid=300, name="orbit-7c", status="busy", cwd="/work/orbit")]
    snap = mac.step(0)
    assert snap.leftovers == () and [s.pid for s in snap.sessions] == [300, 600], (snap.leftovers, snap.sessions)
    assert mac.judge(300).refusal == "session_root" and mac.judge(600).refusal == "session_root"
    fresh = capacity.CapacityEngine(StaticTable(rows, _host()), clock=lambda: NOW, self_pid=PANEL, folder_stat=Folders())
    assert fresh.judge(600, rows[600]["start_us"]).refusal == "session_root", "an outer claude, with no pass behind it"
    assert fresh.judge(300, rows[300]["start_us"]).stoppable, "with no pass, a fleet root is not known to be one"
    # A claude under another claude is the outer one's helper: refused for its parent, not as a root.
    inner = Mac({PANEL: _panel(), 100: _row(50, 300, ("claude",), CLAUDE), 101: _row(100, 50, ("claude", "-p"), CLAUDE)})
    inner.step(0)
    assert inner.judge(101).refusal == "has_parent", inner.judge(101)


SHARED = {
    "GradleDaemon class name": (("/opt/jdk/bin/java", "-Xmx4g", "-cp", "/opt/gradle/lib/launcher.jar", "org.gradle.launcher.daemon.bootstrap.GradleDaemon", "8.5"), JAVA),
    "KotlinCompileDaemon class name": (("java", "-cp", "/opt/k/k.jar", "org.jetbrains.kotlin.daemon.KotlinCompileDaemon"), JAVA),
    "bazel server image": (("bazel(orbit)",), "/opt/bazel/bin/bazel-real"),
    "bazel program": (("bazel",), "/opt/bin/bazel"),
    "buck daemon by path word": (("java", "-jar", "/opt/buck/bin/buckd"), JAVA),
    "buck2": (("buck2", "daemon"), "/opt/bin/buck2"),
    "buck": (("buck",), "/opt/bin/buck"),
    "watchman by path word": (("node", "/opt/watchman/bin/watchman"), NODE),
    "sccache": (("sccache",), "/opt/bin/sccache"),
    "tmux": (("tmux", "new"), "/opt/bin/tmux"),
    "screen": (("screen",), "/usr/bin/screen"),
    "caffeinate": (("caffeinate", "-i"), "/usr/bin/caffeinate"),
    "ollama": (("ollama", "serve"), "/opt/bin/ollama"),
    "docker": (("docker", "compose", "up"), "/opt/bin/docker"),
    "dockerd": (("dockerd",), "/opt/bin/dockerd"),
    "containerd": (("containerd",), "/opt/bin/containerd"),
    "com.docker.backend": (("com.docker.backend",), "/Applications/Docker.app/Contents/MacOS/com.docker.backend"),
    "colima": (("colima", "start"), "/opt/bin/colima"),
    "limactl": (("limactl", "hostagent"), "/opt/bin/limactl"),
    "lima": (("lima",), "/opt/bin/lima"),
    "qemu-system-*": (("qemu-system-aarch64", "-M", "virt"), "/opt/bin/qemu-system-aarch64"),
    "OrbStack": (("OrbStack",), "/Applications/OrbStack.app/Contents/MacOS/OrbStack"),
}


def test_each_shared_daemon_is_refused_by_name_image_or_argv_word() -> None:
    """SPEC 4.5's list, each through the route a real one would take: the program's name, the
    image's name, a path word's last part, a class name's last dotted part."""
    for name, (argv, path) in SHARED.items():
        mac = Mac({PANEL: _panel(), 600: _left(argv=argv, path=path)})
        assert mac.step(0).leftovers == (), name
        assert mac.judge(600).refusal == "shared_daemon", (name, mac.judge(600))
    for argv, path in ((("node", "/work/orbit/screenshot.js"), NODE), (("python3", "tmux_report.py"), "/opt/python/bin/python3")):
        mac = Mac({PANEL: _panel(), 600: _left(argv=argv, path=path)})
        assert mac.judge(600).stoppable, (argv, mac.judge(600))


# ---------------------------------------------------------------------------
# Evidence rows E9, E10, E11 (SPEC section 1)
# ---------------------------------------------------------------------------


def test_e9_four_launchd_parented_dev_processes_and_one_true_leftover() -> None:
    """E9: the plugin's rule matched four processes. Two were launchd jobs (this panel, and an
    app's helper), one held a terminal, one was a true leftover: a 72-hour ``node`` with four
    headless-browser children, 69 MB together. Only that one is listed, with its whole tree."""
    browser = "/opt/chrome-headless/chrome-headless-shell"
    rows = {
        700: _row(1, 120, ("python3", "-m", "cc_usage_widget"), "/opt/python/bin/python3", env={"XPC_SERVICE_NAME": "com.cc-usage-widget"}),
        710: _left(argv=("node", "/opt/helper/app-server.js"), env={"XPC_SERVICE_NAME": "com.openai.codex-helper"}),
        720: _left(tdev=TTY),
        730: _left(mb=29, age=72 * 3600),
        **{731 + index: _row(730, 10, (browser, "--headless"), browser) for index in range(4)},
    }
    mac = Mac(rows, panel=700)
    snap = mac.step(0)
    assert [(l.pid, l.klass, l.evidence, l.procs, l.footprint) for l in snap.leftovers] == [
        (730, "listed", "detached, 72 h", 5, 69 * MIB)
    ], snap.leftovers
    assert [mac.judge(pid).refusal for pid in (700, 710, 720)] == ["panel", "launchd_job", "terminal"]
    verdict = mac.judge(730)
    assert verdict.members == tuple((pid, rows[pid]["start_us"]) for pid in (730, 731, 732, 733, 734)), verdict.members
    assert verdict.footprint == 69 * MIB and verdict.evidence == "detached, 72 h", verdict


def test_e10_a_gradle_daemon_is_shared_whatever_its_size() -> None:
    """E10: a Gradle daemon of about 4 GB with its child, parent launchd, started from a
    terminal 0.8 h earlier. Every other rule would call it big; it is refused as shared."""
    argv, _path = SHARED["GradleDaemon class name"]
    rows = {
        PANEL: _panel(),
        740: _left(argv=argv, path=JAVA, mb=3900, age=0.8 * 3600),
        741: _row(740, 300, ("java", "-cp", "/opt/gradle/lib/worker.jar", "worker.GradleWorkerMain"), JAVA),
    }
    mac = Mac(rows)
    snap = mac.step(0)
    assert snap.leftovers == (), snap.leftovers
    assert mac.judge(740).refusal == "shared_daemon"
    # The same tree without the daemon's class name is what the rule would have stopped.
    rows[740] = _left(argv=("java", "-jar", "/opt/orbit/orbit.jar"), path=JAVA, mb=3900, age=0.8 * 3600)
    assert [(l.pid, l.klass, l.footprint) for l in Mac(rows).step(0).leftovers] == [(740, "big", 4200 * MIB)]


def test_e11_an_unreadable_origin_is_unknown_and_never_interactive() -> None:
    """E11: ``XPC_SERVICE_NAME`` gave no value for 218 of 254 launchd-parented processes.
    No value is *unknown*: never a job, never interactive. Unknown is not evidence for
    *likely* even with the folder gone; it is listed as ``origin unknown``, and a tree of a
    gigabyte is still big (no origin is needed for that)."""
    folders = Folders(gone=("/work/gone",))
    for env in (None, {}, {"XPC_SERVICE_NAME": ""}):
        rows = {PANEL: _panel(), 600: _left(env=env, age=1800, cwd="/work/gone")}
        mac = Mac(rows, folders=folders)
        assert [(l.klass, l.evidence) for l in mac.step(0).leftovers] == [("listed", "origin unknown")], env
        rows[600] = _left(env=env, age=1800, cwd="/work/gone", mb=1100)
        assert [(l.klass, l.evidence) for l in Mac(rows, folders=folders).step(0).leftovers] == [("big", "origin unknown")], env
    # The same process, interactive, is likely: the origin is what made the difference.
    rows = {PANEL: _panel(), 600: _left(age=1800, cwd="/work/gone")}
    assert [(l.klass, l.evidence) for l in Mac(rows, folders=folders).step(0).leftovers] == [("likely", "folder deleted")]
    # An app's interactive descendant reads ``application.…``: interactive too.
    rows = {PANEL: _panel(), 600: _left(env={"XPC_SERVICE_NAME": "application.com.example.orbit.123"}, age=1800, cwd="/work/gone")}
    assert [l.klass for l in Mac(rows, folders=folders).step(0).leftovers] == ["likely"]


# ---------------------------------------------------------------------------
# The classes (SPEC 12.2)
# ---------------------------------------------------------------------------


def _session_mac(name: str | None = "orbit-7c", root_cwd: str | None = "/work/orbit") -> Mac:
    """A live session (root 100) with a child 101 that has a child 102, a middle process 150
    with a child 151, and the panel."""
    rows = {
        PANEL: _panel(),
        100: _row(50, 500, ("claude",), CLAUDE, cwd=root_cwd),
        101: _row(100, 60, ("node", "/work/orbit/node_modules/.bin/vitest"), NODE, env={"XPC_SERVICE_NAME": "0"}),
        102: _row(101, 40, ("node", "/work/orbit/worker.js"), NODE, env={"XPC_SERVICE_NAME": "0"}),
        150: _row(100, 10, ("/bin/zsh",), "/bin/zsh", env={"XPC_SERVICE_NAME": "0"}),
        151: _row(150, 30, ("npm", "run", "dev"), "/opt/node/bin/npm", env={"XPC_SERVICE_NAME": "0"}),
    }
    mac = Mac(rows)
    if name is not None:
        mac.sessions = [SimpleNamespace(pid=100, name=name, status="busy", cwd="/work/orbit")]
    return mac


def test_proven_when_the_session_ends_and_its_child_is_left_to_launchd() -> None:
    """On one pass the process is inside a session's tree; on a later one that root is gone and
    its parent is launchd: proven, with the local time of the pass that found the root gone."""

    def run() -> None:
        mac = _session_mac()
        assert mac.step(0).leftovers == ()
        del mac.rows[100]
        mac.rows[101]["ppid"] = 1
        mac.sessions = []
        snap = mac.step(130)  # 08:02 UTC
        left = mac.by_pid(snap)[101]
        assert (left.klass, left.evidence, left.session) == ("proven", "left by orbit-7c, which ended 08:02", "orbit-7c"), left
        assert (left.procs, left.footprint) == (2, 100 * MIB), left
        assert mac.judge(101).klass == "proven" and mac.judge(101).evidence == "left by orbit-7c, which ended 08:02"
        # Its middle process 150 still lives: 151 is not launchd-parented yet. When 150 exits a
        # pass later, 151 is proven with the time the ROOT was found gone, not this pass's.
        assert 151 not in mac.by_pid(snap)
        del mac.rows[150]
        mac.rows[151]["ppid"] = 1
        later = mac.by_pid(mac.step(240))  # 08:06 UTC
        assert (later[151].klass, later[151].evidence) == ("proven", "left by orbit-7c, which ended 08:02"), later[151]
        assert later[101].evidence == "left by orbit-7c, which ended 08:02", "the time is kept, not refreshed"

    _utc(run)


def test_proven_names_the_folder_or_nothing_never_a_path() -> None:
    def run() -> None:
        for name, root_cwd, expected, session in (
            (None, f"/clients/{CANARY}/orbit", "left by orbit, which ended 08:00", "orbit"),
            (None, None, "its session ended 08:00", ""),
            ("", None, "its session ended 08:00", ""),
        ):
            mac = _session_mac(name=name, root_cwd=root_cwd)
            mac.t -= 10
            mac.step(0)
            del mac.rows[100]
            mac.rows[101]["ppid"] = 1
            mac.sessions = []
            left = mac.by_pid(mac.step(10))[101]
            assert (left.klass, left.evidence, left.session) == ("proven", expected, session), (name, root_cwd, left)
            assert CANARY not in repr(left)

    _utc(run)


def test_detached_while_the_session_lived_is_never_proven() -> None:
    """A process that became launchd-parented while its session was still alive was detached on
    purpose: listed as ``detached from <session>``, and still not proven once the session ends."""
    mac = _session_mac()
    mac.step(0)
    del mac.rows[150]  # its middle process exits; the session goes on
    mac.rows[151]["ppid"] = 1
    left = mac.by_pid(mac.step(10))[151]
    assert (left.klass, left.evidence, left.session) == ("listed", "detached from orbit-7c, 2 h", "orbit-7c"), left
    del mac.rows[100]
    mac.sessions = []
    after = mac.by_pid(mac.step(10))
    assert (after[151].klass, after[151].evidence) == ("listed", "detached from orbit-7c, 2 h"), after[151]
    assert mac.judge(151).klass == "listed"


def test_proven_needs_memory_and_judge_reads_it() -> None:
    """A single reading cannot know a process came from an ended session (SPEC 12.6): a fresh
    engine lists it. The engine that saw it in the tree proves it, in a pass and in ``judge``,
    including a judge that comes before the next pass."""
    mac = _session_mac()
    mac.step(0)
    del mac.rows[100]
    mac.rows[101]["ppid"] = 1
    mac.sync()
    assert mac.judge(101).klass == "proven", "judge between passes: the root is gone on the fresh read"
    fresh = capacity.CapacityEngine(StaticTable(dict(mac.table._procs), _host()), clock=lambda: NOW + 10, self_pid=PANEL, folder_stat=Folders())  # noqa: SLF001
    assert [(l.pid, l.klass) for l in fresh.sample().leftovers] == [(101, "listed")]
    assert fresh.judge(101, mac.rows[101]["start_us"]).klass == "listed"
    # And the other way: a judge between passes where the root still lives reads detached.
    other = _session_mac()
    other.step(0)
    other.rows[101]["ppid"] = 1
    assert other.judge(101).klass == "listed" and other.judge(101).evidence == "detached from orbit-7c, 2 h"


def test_likely_needs_an_interactive_origin_600_seconds_and_a_folder_reason() -> None:
    folders = Folders(gone=("/work/gone",), denied=("/Users/pat/Desktop/orbit",))
    cases = {
        "folder deleted": (dict(cwd="/work/gone"), ("likely", "folder deleted")),
        "agent worktree": (dict(cwd="/work/orbit/.claude/worktrees/lane-7/pkg"), ("likely", "in an agent worktree")),
        "trashed folder": (dict(cwd="/work/.ccd-trash/orbit"), ("likely", "in a trashed folder")),
        "trashed folder with a suffix": (dict(cwd="/work/.ccd-trash-2/orbit"), ("likely", "in a trashed folder")),
        "a folder that exists": (dict(cwd="/work/orbit"), ("listed", "detached, 20 min")),
        "the worktrees folder itself is not a worktree": (dict(cwd="/work/orbit/.claude/worktrees"), ("listed", "detached, 20 min")),
        "a folder it may not look into is not gone": (dict(cwd="/Users/pat/Desktop/orbit"), ("listed", "detached, 20 min")),
        "an unreadable folder is not gone": (dict(cwd=None), ("listed", "detached, 20 min")),
        "a job is refused, not likely": (dict(cwd="/work/gone", env={"XPC_SERVICE_NAME": "com.example.x"}), None),
    }
    for name, (change, expected) in cases.items():
        mac = Mac({PANEL: _panel(), 600: _left(age=1200, **change)}, folders=folders)
        got = [(l.klass, l.evidence) for l in mac.step(0).leftovers]
        assert got == ([expected] if expected else []), (name, got)
        if expected:
            assert (mac.judge(600).klass, mac.judge(600).evidence) == expected, (name, mac.judge(600))
    # 600 s is the line: 599 s is too young, 600 s is old enough.
    for age, klass in ((599.0, "listed"), (600.0, "likely")):
        mac = Mac({PANEL: _panel(), 600: _left(age=age, cwd="/work/gone")}, folders=folders)
        assert [l.klass for l in mac.step(0).leftovers] == [klass], age
    # Proven comes first: a proven leftover in a deleted folder is proven.
    mac = _session_mac()
    mac.folders.gone.add("/work/gone")
    mac.rows[101]["cwd"] = "/work/gone"
    mac.step(0)
    del mac.rows[100]
    mac.rows[101]["ppid"] = 1
    assert mac.by_pid(mac.step(10))[101].klass == "proven"


def test_big_needs_no_age_and_holds_while_the_tree_holds_ninety_percent() -> None:
    """Big: origin interactive or unknown, a tree of 1 GB or more, from the first pass. Once
    big it stays big while the tree holds 90 % of that (921.6 MB), so a tree swinging between
    1,000 and 1,050 MB does not change class with every pass."""
    young = Mac({PANEL: _panel(), 600: _left(mb=900, age=30), 601: _row(600, 124, ("node", "/x/w.js"), NODE)})
    assert [(l.klass, l.evidence, l.footprint) for l in young.step(0).leftovers] == [("big", "detached, 0 min", GIB)]
    assert young.judge(600).klass == "big"
    under = Mac({PANEL: _panel(), 600: _left(mb=1023, age=30)})
    assert [l.klass for l in under.step(0).leftovers] == ["listed"]
    rows = {PANEL: _panel(), 600: _left(mb=1000)}
    mac = Mac(rows)
    assert [l.klass for l in mac.step(0).leftovers] == ["listed"], "1,000 MB is under the line until it has crossed it"
    seen = []
    for index in range(20):
        rows[600]["footprint"] = (1050 if index % 2 == 0 else 1000) * MIB
        seen.append(mac.step().leftovers[0].klass)
    assert seen == ["big"] * 20, seen
    assert mac.judge(600).klass == "big", "judge reads the latch"
    rows[600]["footprint"] = 922 * MIB
    assert mac.step().leftovers[0].klass == "big", "922 MB is above 90 % of 1 GB"
    rows[600]["footprint"] = 921 * MIB
    assert mac.step().leftovers[0].klass == "listed", "921 MB is below 90 % of 1 GB"
    rows[600]["footprint"] = 1000 * MIB
    assert mac.step().leftovers[0].klass == "listed", "the latch was released"
    assert mac.judge(600).klass == "listed"


def test_listed_evidence_and_ages() -> None:
    """``detached, <age>`` for an interactive origin, ``origin unknown`` otherwise; the age as
    ``N min`` under an hour, ``N h`` under 100 hours, ``N d`` from there."""
    for age, words in (
        (59, "0 min"),
        (61, "1 min"),
        (3599, "59 min"),
        (3600, "1 h"),
        (72 * 3600, "72 h"),
        (100 * 3600 - 1, "99 h"),
        (100 * 3600, "4 d"),
        (9 * 86400 + 5, "9 d"),
    ):
        mac = Mac({PANEL: _panel(), 600: _left(age=age)})
        left = mac.step(0).leftovers[0]
        assert (left.klass, left.evidence) == ("listed", f"detached, {words}"), (age, left)
        assert abs(left.age_seconds - age) < 1e-3, (age, left.age_seconds)


def test_leftovers_are_sorted_and_carry_their_tree() -> None:
    def run() -> None:
        mac = _session_mac()
        mac.folders.gone.add("/work/gone")
        mac.rows.update(
            {
                600: _left(mb=20),
                610: _left(mb=300),
                620: _left(mb=2048, env=None),
                630: _left(mb=10, cwd="/work/gone"),
            }
        )
        mac.step(0)
        del mac.rows[100]
        mac.rows[101]["ppid"] = 1
        mac.sessions = []
        snap = mac.step(0)
        assert [(l.pid, l.klass) for l in snap.leftovers] == [
            (101, "proven"),
            (620, "big"),
            (630, "likely"),
            (610, "listed"),
            (600, "listed"),
        ], snap.leftovers

    _utc(run)


def test_the_never_row_wins_over_every_class() -> None:
    """A process that would be proven, likely or big is still refused when any code of the
    never row holds for it: a terminal, a job label, a shared daemon, an app's own executable."""

    def proven(**change: Any) -> tuple[Mac, int]:
        mac = _session_mac()
        mac.rows[101].update(change)  # a process's argv, image and origin are its own from birth
        mac.step(0)
        del mac.rows[100]
        mac.rows[101]["ppid"] = 1
        mac.sessions = []
        return mac, 101

    def likely(**change: Any) -> tuple[Mac, int]:
        mac = Mac({PANEL: _panel(), 600: _left(age=1200, cwd="/work/gone", **change)}, folders=Folders(gone=("/work/gone",)))
        return mac, 600

    def big(**change: Any) -> tuple[Mac, int]:
        return Mac({PANEL: _panel(), 600: _left(mb=3000, **change)}), 600

    changes = {
        "terminal": dict(tdev=TTY),
        "launchd_job": dict(env={"XPC_SERVICE_NAME": "com.example.orbit-agent"}),
        "shared_daemon": dict(argv=("node", "/opt/watchman/bin/watchman")),
        "app_main": dict(argv=("node",), path="/Applications/Orbit.app/Contents/MacOS/node"),
    }
    for klass, build in (("proven", proven), ("likely", likely), ("big", big)):
        mac, pid = build()
        assert mac.by_pid(mac.step(10))[pid].klass == klass, klass
        for code, change in changes.items():
            mac, pid = build(**change)
            snap = mac.step(10)
            assert pid not in mac.by_pid(snap), (klass, code, snap.leftovers)
            assert mac.judge(pid).refusal == code, (klass, code, mac.judge(pid))


# ---------------------------------------------------------------------------
# Memory and reads (task: this panel had two leaks)
# ---------------------------------------------------------------------------


def _items(value: Any, seen: set[int] | None = None) -> int:
    seen = set() if seen is None else seen
    if id(value) in seen or isinstance(value, (str, bytes, int, float, bool, type(None))):
        return 0
    seen.add(id(value))
    if isinstance(value, dict):
        return len(value) + sum(_items(k, seen) + _items(v, seen) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)) or type(value).__name__ == "deque":
        return len(value) + sum(_items(v, seen) for v in value)
    slots = getattr(type(value), "__slots__", ())
    attrs = dict(getattr(value, "__dict__", {}))
    attrs.update({name: getattr(value, name) for name in slots if hasattr(value, name)})
    return sum(_items(v, seen) for v in attrs.values())


def test_ten_thousand_pids_through_sessions_that_end_leave_the_engine_small() -> None:
    """Ten thousand synthetic pids, in sessions that start, get a pass, and end with their
    children left to launchd (proven), some stopped and some big. Every memory of lineage, of
    the big latch and of stops is pruned when its process exits."""
    rows: dict[int, dict[str, Any]] = {PANEL: _panel()}
    mac = Mac(rows)
    mac.step()
    baseline = _items({k: v for k, v in mac.engine.__dict__.items() if k not in ("_table", "_clock", "_folder_stat")})
    peak = 0
    for batch in range(500):
        root = 10_000 + batch * 20
        rows[root] = _row(50, 500, ("claude",), CLAUDE)
        for index in range(1, 20):
            rows[root + index] = _row(root if index < 12 else 1, 1100 if index == 15 else 30, ("node", f"/work/w{index}.js"), NODE, env={"XPC_SERVICE_NAME": "0"})
        mac.step()
        del rows[root]
        for index in range(1, 12):
            rows[root + index]["ppid"] = 1
        snap = mac.step()
        assert sum(1 for l in snap.leftovers if l.klass == "proven") == 11, (batch, snap.leftovers)
        mac.engine.note_stop(root + 1, rows[root + 1]["start_us"])
        peak = max(peak, len(mac.engine._lineage))  # noqa: SLF001
        for index in range(1, 20):
            del rows[root + index]
    for _ in range(3):
        mac.step()
    engine = mac.engine
    assert peak <= 20, peak
    assert (len(engine._lineage), len(engine._big), len(engine._stopped)) == (0, 0, 0), (  # noqa: SLF001
        len(engine._lineage), len(engine._big), len(engine._stopped)  # noqa: SLF001
    )
    after = _items({k: v for k, v in engine.__dict__.items() if k not in ("_table", "_clock", "_folder_stat")})
    assert after <= baseline + 600, (baseline, after)


def test_a_pass_reads_the_environment_and_folders_of_few_processes_and_the_environment_once() -> None:
    """Trap 2.9 and cost: ``XPC_SERVICE_NAME`` is the only environment key read, only for a
    launchd-parented process, once per identity (it cannot change); a working directory is read
    only for a session root and for an interactive launchd-parented developer process old enough
    to be *likely* (it can change, so on every pass). The forty children of a session are read
    for neither."""
    rows: dict[int, dict[str, Any]] = {
        PANEL: _panel(),
        100: _row(50, 500, ("claude",), CLAUDE),
        **{200 + i: _row(100, 20, ("node", f"/work/w{i}.js"), NODE, env={"XPC_SERVICE_NAME": "0"}) for i in range(40)},
        **{300 + i: _left(argv=("/opt/tools/bin/orbitd",), path="/opt/tools/bin/orbitd") for i in range(5)},
        **{400 + i: _left(age=1200) for i in range(3)},
        410: _left(age=60),
        420: _left(age=1200, env=None),
    }
    mac = Mac(rows)
    for _ in range(5):
        mac.step()
    env = mac.table.env_reads
    assert {key for _pid, key in env} == {"XPC_SERVICE_NAME"}, env
    launchd = {pid for pid, row in rows.items() if row["ppid"] == 1}
    assert {pid for pid, _key in env} <= launchd, sorted({pid for pid, _key in env} - launchd)
    # An answer is final at once; no answer is read three times before it is believed (420).
    counts = {pid: sum(1 for p, _key in env if p == pid) for pid, _key in env}
    assert {pid: n for pid, n in counts.items() if n != 1} == {420: 3}, counts
    cwd = mac.table.cwd_reads
    assert set(cwd) == {100, 400, 401, 402}, sorted(set(cwd))
    assert len([pid for pid in cwd if pid == 400]) == 5, "the working directory can change: once a pass"


# ---------------------------------------------------------------------------
# Stop states and judge (SPEC 12.4)
# ---------------------------------------------------------------------------


def test_stop_states_follow_the_engine_clock_and_are_pruned() -> None:
    rows = {PANEL: _panel(), 600: _left()}
    mac = Mac(rows)
    assert mac.step(0).leftovers[0].stop_state == ""
    mac.engine.note_stop(600, rows[600]["start_us"])
    assert mac.step(4.9).leftovers[0].stop_state == "stopping"
    assert mac.step(0.1).leftovers[0].stop_state == "still_running", "5.0 s after the stop"
    assert mac.step(60).leftovers[0].stop_state == "still_running"
    # The identity is gone: the record goes. A new process on the same pid is not "stopping".
    del rows[600]
    mac.step()
    assert mac.engine._stopped == {}, mac.engine._stopped  # noqa: SLF001
    rows[600] = _left(age=30)
    assert mac.step().leftovers[0].stop_state == ""
    # The note is kept for the right identity only.
    mac.engine.note_stop(600, rows[600]["start_us"] + 1)
    assert mac.step().leftovers[0].stop_state == "" and mac.engine._stopped == {}  # noqa: SLF001


def test_the_monitor_publishes_the_turn_from_stopping_to_still_running() -> None:
    """A row that reads ``stopping…`` must turn into "Force stop" five seconds later, which a
    snapshot the monitor did not hand on would never show (it hands back the SAME object while
    nothing a person can see has changed)."""
    rows = {PANEL: _panel(), 600: _left()}
    clock = [NOW]
    table = StaticTable(rows, _host())
    monitor = capacity.CapacityMonitor(settings=lambda: {}, table=table, clock=lambda: clock[0])
    first = monitor.refresh()
    assert first is not None and first.leftovers[0].stop_state == ""
    monitor.note_stop(600, rows[600]["start_us"])
    clock[0] += 1
    stopping = monitor.refresh()
    assert stopping is not first and stopping is not None and stopping.leftovers[0].stop_state == "stopping"
    clock[0] += 5
    still = monitor.refresh()
    assert still is not stopping and still is not None and still.leftovers[0].stop_state == "still_running"
    assert monitor.judge(600, rows[600]["start_us"]).stoppable and monitor.identity(600) == rows[600]["start_us"]


def test_judge_is_a_fresh_read_and_lists_the_tree_parent_first() -> None:
    rows = {
        PANEL: _panel(),
        600: _left(mb=10),
        601: _row(600, 20, ("node", "/x/a.js"), NODE),
        602: _row(600, 30, ("node", "/x/b.js"), NODE),
        603: _row(601, 40, ("node", "/x/c.js"), NODE),
        604: _row(603, 50, ("node", "/x/d.js"), NODE),
        605: _row(602, 60, ("node", "/x/e.js"), NODE, uid=UID + 1, ruid=UID + 1),
    }
    mac = Mac(rows)
    snap = mac.step(0)
    assert [(l.pid, l.procs, l.footprint) for l in snap.leftovers] == [(600, 5, 150 * MIB)], snap.leftovers
    verdict = mac.judge(600)
    order = [pid for pid, _start in verdict.members]
    assert order[0] == 600 and sorted(order) == [600, 601, 602, 603, 604], order
    for pid in order[1:]:
        assert order.index(rows[pid]["ppid"]) < order.index(pid), (pid, order)
    assert verdict.footprint == 150 * MIB and verdict.label == "node server.js", verdict
    # A fresh read: after the pass the process took a terminal. The snapshot still lists it;
    # judge refuses it.
    rows[600]["tdev"] = TTY
    assert mac.judge(600).refusal == "terminal"
    rows[600]["tdev"] = procs.NODEV
    rows[601]["footprint"] = 2 * GIB
    again = mac.judge(600)
    assert again.footprint == (10 + 2048 + 30 + 40 + 50) * MIB and again.klass == "big", again


# ---------------------------------------------------------------------------
# Privacy (trap 2.9)
# ---------------------------------------------------------------------------


def test_a_canary_in_an_argv_a_folder_an_environment_or_a_path_reaches_no_leftover() -> None:
    """Whatever class or refusal a process ends in, the canary planted in its argv, its working
    directory, its environment (``XPC_SERVICE_NAME`` included) and the folders of its
    executable reaches no field of any Leftover or Verdict."""
    secret_path = f"/opt/{CANARY}/bin/node"
    folders = Folders(gone=(f"/work/{CANARY}",))

    def run() -> None:
        argv = ("node", f"/work/{CANARY}/server.js", f"--token={CANARY}", CANARY)
        env = {"XPC_SERVICE_NAME": f"application.{CANARY}", "TOKEN": CANARY}
        rows = {
            PANEL: _panel(),
            100: _row(50, 500, ("claude", f"--key={CANARY}"), CLAUDE, cwd=f"/clients/{CANARY}/orbit", env=env),
            101: _row(100, 60, argv, secret_path, cwd=f"/work/{CANARY}", env=env),
            600: _left(argv=argv, path=secret_path, env=env, cwd=f"/work/{CANARY}", age=1200),  # likely
            601: _left(argv=argv, path=secret_path, env=env, cwd=f"/x/{CANARY}/.claude/worktrees/{CANARY}", age=1200),
            602: _left(argv=argv, path=secret_path, env={"TOKEN": CANARY}, cwd=f"/x/{CANARY}", mb=2000),  # big
            603: _left(argv=argv, path=secret_path, env={"TOKEN": CANARY}, cwd=f"/x/{CANARY}"),  # listed
            610: _left(argv=argv, path=secret_path, env={"XPC_SERVICE_NAME": f"com.{CANARY}"}, cwd=f"/x/{CANARY}"),
            611: _left(argv=argv, path=secret_path, env=env, tdev=TTY, cwd=f"/x/{CANARY}"),
            612: _left(argv=(*argv, "org.gradle.launcher.daemon.bootstrap.GradleDaemon"), path=secret_path, env=env),
            613: _left(argv=(f"/Applications/{CANARY}.app/Contents/MacOS/node",), path=f"/Applications/{CANARY}.app/Contents/MacOS/node", env=env),
            614: _left(argv=(f"/opt/{CANARY}/orbitd", CANARY), path=f"/opt/{CANARY}/orbitd", env=env),
        }
        mac = Mac(rows, folders=folders)
        first = mac.step(0)
        del mac.rows[100]
        mac.rows[101]["ppid"] = 1
        snap = mac.step(10)
        klasses = {l.pid: l.klass for l in snap.leftovers}
        assert klasses == {101: "proven", 600: "likely", 601: "likely", 602: "big", 603: "listed"}, klasses
        assert mac.by_pid(snap)[101].evidence == "left by orbit, which ended 08:00", mac.by_pid(snap)[101]
        verdicts = [mac.judge(pid) for pid in rows if pid in mac.rows]
        refusals = {v.pid: v.refusal for v in verdicts if not v.stoppable}
        assert refusals == {PANEL: "panel", 610: "launchd_job", 611: "terminal", 612: "shared_daemon", 613: "app_main", 614: "not_dev_tool"}, refusals
        for item in (first, snap, *verdicts):
            assert "CANARY" not in repr(item), item

    _utc(run)


# ---------------------------------------------------------------------------
# The figure (SPEC 12.7)
# ---------------------------------------------------------------------------


class Figure:
    """One 500 MB seat and a 4 GB reserve: ``n`` sets this pass's reading directly."""

    def __init__(self) -> None:
        self.t = NOW
        self.n = 6
        self.ok = True
        self.table = StaticTable({100: _row(50, 500, ("claude",), CLAUDE)}, None)
        self.table.host = self._host  # type: ignore[method-assign]
        self.engine = capacity.CapacityEngine(self.table, clock=lambda: self.t, self_pid=PANEL, folder_stat=Folders())

    def _host(self) -> HostSample | None:
        if not self.ok:
            return None
        return _host(free=0, purgeable=0, file_backed=4 * GIB + self.n * 500 * MIB + 100 * MIB, swap_used=0)

    def step(self, n: int, seconds: float = 10.0) -> capacity.CapacitySnapshot:
        self.n = n
        self.t += seconds
        return self.engine.sample((), {"capacity_reserve_gb": 4, "capacity_notify_left": 2})


def test_the_figure_falls_at_once_and_rises_after_180_seconds_without_a_lower_reading() -> None:
    fig = Figure()
    readings = [6, 3] + [9] * 20
    snaps = [fig.step(n, 0 if index == 0 else 10) for index, n in enumerate(readings)]
    assert [s.headroom_now for s in snaps] == readings
    shown = [s.headroom for s in snaps]
    # The 3 is read at +10 s; it leaves the window 180 s later, at +190 s (pass 19).
    assert shown == [6, 3] + [3] * 17 + [9] * 3, shown
    assert snaps[18].reason == "There is room for 3 more sessions of about 500 MB.", snaps[18].reason
    assert snaps[19].reason == "There is room for 9 more sessions of about 500 MB.", snaps[19].reason
    # A lower reading inside the window holds the figure down again, from that reading.
    more = [fig.step(n) for n in (9, 4, 9, 9)]
    assert [s.headroom for s in more] == [9, 4, 4, 4]


class PressureFigure(Figure):
    """The same seat fixture with the kernel's pressure level set for each pass."""

    def __init__(self) -> None:
        self.level = procs.PRESSURE_NORMAL
        super().__init__()

    def _host(self) -> HostSample | None:
        from dataclasses import replace as _replace

        host = super()._host()
        return None if host is None else _replace(host, pressure=self.level)

    def at(self, level: Any, seconds: float = 10.0) -> capacity.CapacitySnapshot:
        self.level = level
        return self.step(6, seconds)


def test_the_worst_pressure_level_of_the_last_180_seconds_is_kept_beside_the_figure() -> None:
    """SPEC 13.4: on the evening this was measured the kernel's level dipped to normal for
    30 to 210 s, about seven times an hour. The start-another answer reads the worst level
    of the window, so it does not say yes for those thirty seconds."""
    from dataclasses import replace

    fig = PressureFigure()
    first = fig.at(procs.PRESSURE_WARNING, 0)
    assert (first.machine.pressure, first.pressure_recent) == ("warning", "warning")
    dips = [fig.at(procs.PRESSURE_NORMAL) for _ in range(18)]  # +10 s to +180 s
    assert [s.machine.pressure for s in dips] == ["normal"] * 18
    # The warning was read at +0; it leaves the window 180 s later, on the eighteenth pass.
    assert [s.pressure_recent for s in dips] == ["warning"] * 17 + ["normal"], [s.pressure_recent for s in dips]
    # The worst level wins, whatever came after it.
    assert fig.at(procs.PRESSURE_CRITICAL).pressure_recent == "critical"
    assert fig.at(procs.PRESSURE_WARNING).pressure_recent == "critical"
    # It is part of what a person can see change: the answer's sentence rests on it.
    calm = dips[-1]
    assert replace(calm, pressure_recent="warning").display_key() != calm.display_key()
    # With a long interval the window holds this pass alone.
    slow = PressureFigure()
    assert [slow.at(level, 300).pressure_recent for level in (procs.PRESSURE_WARNING, procs.PRESSURE_NORMAL)] == ["warning", "normal"]
    # A pass that could not read the host keeps nothing and says nothing.
    slow.ok = False
    assert slow.at(procs.PRESSURE_WARNING).pressure_recent == ""


def test_the_states_step_on_this_passs_reading_not_on_the_figure() -> None:
    """One dip to 2 shows ``+2`` for three minutes, but "few left" needs a minute of readings at
    2 or under, and a dip of one pass is not that: the state stays calm."""
    fig = Figure()
    snaps = [fig.step(6, 0), fig.step(2)] + [fig.step(6) for _ in range(20)]
    assert [s.headroom for s in snaps[:3]] == [6, 2, 2]
    assert all(s.state == "calm" for s in snaps), [s.states for s in snaps]
    assert snaps[2].reason == "There is room for 2 more sessions of about 500 MB.", snaps[2].reason
    held = Figure()
    lows = [held.step(6, 0)] + [held.step(2) for _ in range(7)]
    assert lows[-1].state == "few_left", [s.states for s in lows]


def test_the_figure_with_a_long_interval_is_the_reading_itself() -> None:
    fig = Figure()
    readings = [6, 3, 9, 2, 8]
    snaps = [fig.step(n, 300) for n in readings]
    assert [s.headroom for s in snaps] == readings == [s.headroom_now for s in snaps]
    # Exactly 180 s apart: the older reading has left the window.
    fig2 = Figure()
    assert [fig2.step(n, 180).headroom for n in (2, 7)] == [2, 7]
    assert [fig2.step(n, 179).headroom for n in (8,)] == [7]


def test_a_one_shot_reading_shows_its_last_pass_not_the_lower_of_two() -> None:
    """``collect_once`` takes two passes half a second apart so that CPU shares are real. The
    first one's headroom is not history: a command that printed "the lowest reading of the last
    3 minutes" over two readings half a second apart was saying something it did not have.
    The figure a command shows is its last reading, and the sentence beside it uses that."""
    host_low = _host(free=int(5.0 * GIB), purgeable=0, file_backed=0)
    host_high = _host(free=int(9.0 * GIB), purgeable=0, file_backed=0)
    table = Counting({600: _left()}, None)
    hosts = [host_low, host_high]
    table.host = lambda: hosts.pop(0) if len(hosts) > 1 else hosts[0]  # type: ignore[method-assign]
    snap = capacity.collect_once((), {"capacity_reserve_gb": 4}, table=table, cpu_window=0.0, self_pid=0)
    assert snap.ok and snap.headroom_now is not None and snap.headroom_now >= 2, snap
    assert snap.headroom == snap.headroom_now, (snap.headroom, snap.headroom_now)
    assert f"room for {snap.headroom} more session" in snap.reason, snap.reason
    low = capacity.collect_once((), {"capacity_reserve_gb": 4}, table=Counting({600: _left()}, host_low), cpu_window=0.0, self_pid=0)
    assert low.headroom < snap.headroom, "the two hosts must give different figures for this test to mean anything"


def test_a_failed_pass_adds_no_reading_and_the_ring_is_bounded() -> None:
    fig = Figure()
    fig.step(6, 0)
    fig.step(1)
    fig.ok = False
    failed = fig.step(9)
    assert failed.ok is False and failed.headroom is None and failed.headroom_now is None
    assert len(fig.engine._readings) == 2, fig.engine._readings  # noqa: SLF001
    fig.ok = True
    assert fig.step(9, 200).headroom == 9, "the low reading was 210 s ago; the failed pass left nothing"
    for _ in range(3000):
        fig.step(7, 0.05)
    assert len(fig.engine._readings) <= 512, len(fig.engine._readings)  # noqa: SLF001
    # A clock that steps back starts the window over rather than keeping a reading "from the future".
    fig.step(1, 1)
    assert fig.step(8, -3600).headroom == 8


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
