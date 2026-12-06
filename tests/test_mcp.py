"""What each session's MCP servers cost (SPEC-CAPACITY 19.1), and the Capacity fields wave 7 adds.

===  ===================================================================  ==============================================
 1   a session keeps every direct child: label, subtree, start, terminal  test_a_session_keeps_every_direct_child_*
 2   an unread figure is None, never zero (kids, load15)                  test_*_unread_*
 3   the children come from the pass already made, not a second walk      test_the_children_come_from_the_one_walk_*
 4   dev_counts holds developer tools only, largest first, 40 at most     test_dev_counts_*
 5   the server rule: each branch                                         test_the_server_rule_*
 6   a kind across sessions, the sentence, no server at all               test_a_kind_in_several_sessions_*, test_no_*
 7   a canary argv, path or environment value reaches nothing             test_a_canary_*
 8   the tool-call counter: names only, MCP only, replace on a re-read    test_the_counter_*
 9   a kind is tied to a server by name, or says it cannot be             test_a_kind_is_tied_*, test_an_untied_*
10   the doctor's finding: three sessions, under half, calls known        test_the_finding_*
11   --json is an allow-list                                              test_to_json_is_an_allow_list
12   idle sessions need no tie; unknown when a count would be a guess      test_idle_sessions_*, test_the_idle_finding_*
13   a kind's names and figure apart, text their join                     test_a_kind_gives_its_names_*
14   the kinds of core under the Mac's own names (E1)                     test_*_kinds_of_core_*, test_an_unread_or_odd_*
15   vitest's titles and tsgo reach dev_counts (E3); live read skip said  test_vitest_titles_*, test_a_*node_titled_*
16   a server name is a short word or not counted, not stored (X7)        test_a_server_name_is_a_short_word_*
17   a tool-use record without usage still counts its calls (X8 b)        test_a_tool_use_record_without_*
18   idle means since yesterday, and both days whole or unknown (X8 a)    test_the_recent_calls_are_two_whole_days_*
======================================================================  ==============================================

Fixtures are synthetic (:class:`~cc_usage_widget.procs.StaticTable`, transcripts written in a
temporary folder); nothing here reads or signals a live process or reads ``~/.claude``. Design
numbers are literals. The day keys handed to the store are synthetic inputs (the store reads no
clock); transcripts that the indexer reads are stamped with the real time, as the indexer's own
tests do. Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_mcp.py
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import time
import traceback
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, mcp, procs  # noqa: E402
from cc_usage_widget.attribution import AttributionPass, AttributionStore, mcp_server  # noqa: E402
from cc_usage_widget.contracts import local_day_key  # noqa: E402
from cc_usage_widget.indexer import Indexer  # noqa: E402
from cc_usage_widget.pricing import DEFAULT_PRICING  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CLAUDE = "/opt/tools/claude/versions/2.1.336"
NODE = "/opt/node/bin/node"
ZSH = "/bin/zsh"
CANARY = "MCP_CANARY_7c41_do_not_leak"
ROOT_START = 1_000_000_000_000  # microseconds: the session root began at 1,000,000 s
TTY = 0x10000005
DAY_1, DAY_2, DAY_3, DAY_0 = "2030-01-10", "2030-01-11", "2030-01-12", "2030-01-09"


def _host(**over: Any) -> HostSample:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB,
        free=4 * GIB,
        purgeable=1 * GIB,
        inactive=8 * GIB,
        file_backed=5 * GIB,
        compressor_occupied=2 * GIB,
        compressor_stored=6 * GIB,
        swap_used=0,
        swap_total=0,
        pressure=procs.PRESSURE_NORMAL,
        load1=4.0,
        load5=3.5,
        load15=3.25,
        ncpu=18,
        cpu_idle_ticks=500,
        cpu_total_ticks=1000,
        thermal="nominal",
        disk_free=600 * GIB,
        disk_total=1800 * GIB,
    )
    base.update(over)
    return HostSample(**base)


def _proc(ppid: int, mb: float | None, argv: tuple[str, ...], path: str, *, after: float = 0.0, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(
        ppid=ppid,
        uid=UID,
        ruid=UID,
        argv=argv,
        path=path,
        cwd="/work/orbit",
        start_us=ROOT_START + int(after * 1e6),
    )
    if mb is not None:
        row["footprint"] = int(mb * MIB)
        row["resident"] = int(mb * MIB) // 2
    row.update(over)
    return row


def _root(pid: int = 100, mb: float = 400) -> dict[int, dict[str, Any]]:
    return {pid: _proc(50, mb, ("claude",), CLAUDE, tdev=TTY)}


def _engine(rows: dict[int, dict[str, Any]], host: HostSample | None = None, **kw: Any) -> capacity.CapacityEngine:
    table = StaticTable(rows, host or _host())
    return capacity.CapacityEngine(table, clock=lambda: 1_000_100.0, self_pid=1, folder_stat=lambda _p: None, **kw)


def _snapshot(rows: dict[int, dict[str, Any]], **kw: Any) -> capacity.CapacitySnapshot:
    snap = _engine(rows, **kw).sample()
    assert snap.ok, snap.notes
    return snap


def _session(snap: capacity.CapacitySnapshot, pid: int) -> capacity.SessionLoad:
    return next(s for s in snap.sessions if s.pid == pid)


# ---------------------------------------------------------------------------
# 1-4. The Capacity fields
# ---------------------------------------------------------------------------


def test_a_session_keeps_every_direct_child_with_its_subtree_start_and_terminal() -> None:
    """19.1 reads its servers from here: every direct child, not the three largest that
    ``children`` keeps, with the footprint of the child's whole subtree (a server that forks a
    worker holds both), its start after the root, and whether it has a terminal."""
    rows = _root()
    rows[101] = _proc(100, 120, ("node", "/srv/tools/server.mjs"), NODE, after=2.5, tdev=TTY)
    rows[102] = _proc(101, 80, ("node", "/srv/tools/worker.mjs"), NODE, after=3.0, tdev=TTY)
    rows[103] = _proc(100, 6, ("zsh", "-c", "ls"), ZSH, after=40.0)
    rows[104] = _proc(100, 1, ("caffeinate", "-i"), "/usr/bin/caffeinate", after=90.0, tdev=TTY)
    snap = _snapshot(rows)
    kids = _session(snap, 100).kids
    assert kids == (
        ("node server.mjs", 200 * MIB, 2.5, True),
        ("zsh", 6 * MIB, 40.0, False),
        ("caffeinate", 1 * MIB, 90.0, True),
    ), kids
    assert [f.name for f in fields(capacity.SessionLoad)][-1] == "kids"
    assert "waiting_minutes" not in [f.name for f in fields(capacity.SessionLoad)], "a name nothing writes stays deleted"


def test_an_unread_child_footprint_is_none_and_never_zero() -> None:
    """A child (or a member of its subtree) whose usage could not be read is still listed, with
    its footprint unknown: drawn as zero it would tell the person the server holds nothing."""
    rows = _root()
    rows[101] = _proc(100, None, ("node", "/srv/tools/server.mjs"), NODE, after=1.0)
    rows[102] = _proc(100, 50, ("node", "/srv/tools/other.mjs"), NODE, after=1.5)
    rows[103] = _proc(102, None, ("node", "/srv/tools/helper.mjs"), NODE, after=2.0)
    kids = _session(_snapshot(rows), 100).kids
    assert kids == (("node server.mjs", None, 1.0, False), ("node other.mjs", None, 1.5, False)), kids


class _Counting(StaticTable):
    """Counts the walks of the table: what a second walk for the children would add."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pid_lists = 0
        self.info_reads = 0

    def pids(self) -> Any:
        self.pid_lists += 1
        return super().pids()

    def info(self, pid: int) -> Any:
        self.info_reads += 1
        return super().info(pid)


def test_the_children_come_from_the_one_walk_of_the_table() -> None:
    """The pass runs every 10 s on a Mac with 600 processes: the children are taken from the
    map the pass already builds, so one pass lists the table once and reads each process once."""
    rows = _root()
    for index in range(6):
        rows[101 + index] = _proc(100, 10, ("node", f"/srv/tools/s{index}.mjs"), NODE, after=1.0 + index)
    table = _Counting(rows, _host())
    engine = capacity.CapacityEngine(table, clock=lambda: 1_000_100.0, self_pid=1, folder_stat=lambda _p: None)
    snap = engine.sample()
    assert len(_session(snap, 100).kids) == 6
    assert table.pid_lists == 1, f"the table was listed {table.pid_lists} times in one pass"
    assert table.info_reads == 7, f"{table.info_reads} info reads for 7 processes"


def test_dev_counts_hold_developer_tools_only_largest_first() -> None:
    """The tuning counters read test workers and typechecks from here, by label: an app or a
    process that is not a developer tool would count as a test worker that is not one."""
    rows = _root(mb=300)
    rows[101] = _proc(100, 200, ("node", "/x/node_modules/.bin/vitest"), NODE, after=60.0)
    rows[102] = _proc(101, 150, ("node", "/x/node_modules/.bin/vitest"), NODE, after=61.0)
    rows[103] = _proc(100, 90, ("python3", "/srv/tools/check.py"), "/usr/bin/python3", after=70.0)
    rows[104] = _proc(50, 900, ("/Applications/Foo.app/Contents/MacOS/Foo",), "/Applications/Foo.app/Contents/MacOS/Foo")
    rows[105] = _proc(50, 5, ("caffeinate", "-i"), "/usr/bin/caffeinate")
    snap = _snapshot(rows)
    assert snap.dev_counts == (
        ("node vitest", 2, 350 * MIB),
        ("claude", 1, 300 * MIB),
        ("python3 check.py", 1, 90 * MIB),
    ), snap.dev_counts
    assert [f.name for f in fields(capacity.CapacitySnapshot)][-1] == "dev_counts"


def test_vitest_titles_and_tsgo_reach_dev_counts_under_their_own_labels() -> None:
    """E3 of the wave 7 join: vitest writes ``node (vitest)`` over its runner's argv[0] and
    ``node (vitest N)`` over each worker's, erasing the rest; read as plain ``node`` they were
    every other node process and the test workers could not be counted. The title is matched
    whole, nothing else of the argv is read, and only for a node image: a look-alike title
    with more after it, or on another program, gets no vitest label. tsgo, TypeScript 7's
    native typecheck, is a developer tool, so its runs reach the counts."""
    rows = _root(mb=300)
    rows[101] = _proc(100, 100, ("node (vitest)", "", ""), NODE, after=60.0)
    for index in range(3):
        rows[110 + index] = _proc(101, 200, (f"node (vitest {index + 1})", "", ""), NODE, after=61.0)
    rows[120] = _proc(100, 70, ("tsgo", "--noEmit"), "/x/node_modules/@typescript/native-preview/bin/tsgo", after=80.0)
    rows[121] = _proc(100, 60, ("node (vitest 2) " + CANARY, "", ""), NODE, after=81.0)
    rows[122] = _proc(100, 50, ("node (vitest x)",), NODE, after=82.0)
    snap = _snapshot(rows)
    assert snap.dev_counts == (
        ("node vitest worker", 3, 600 * MIB),
        ("claude", 1, 300 * MIB),
        ("node", 2, 110 * MIB),  # the two look-alike titles: plain node, never vitest
        ("node vitest", 1, 100 * MIB),
        ("tsgo", 1, 70 * MIB),
    ), snap.dev_counts
    assert CANARY not in repr(snap.dev_counts)
    assert capacity.label_for(("node (vitest 2)",), "/usr/bin/python3") != "node vitest worker", "a node image only"
    assert capacity.is_dev_tool(("tsgo",), "") and capacity.is_dev_tool(("/x/bin/tsgo", "-p", "."), "/x/bin/tsgo")


def test_a_node_titled_by_vitest_is_labelled_as_vitest() -> None:
    """X15 of the wave 7 fix round: the part of the vitest check that needs no live process
    always runs. The argv shapes a ``process.title`` leaves (the title alone, or the title with
    the emptied words after it) through ``label_for`` with a node image."""
    for argv in (("node (vitest 3)",), ("node (vitest 3)", "", "")):
        assert capacity.label_for(argv, NODE) == "node vitest worker", (argv, capacity.label_for(argv, NODE))
    for argv in (("node (vitest)",), ("node (vitest)", "", "")):
        assert capacity.label_for(argv, NODE) == "node vitest", (argv, capacity.label_for(argv, NODE))


class _Skip(Exception):
    """A check this Mac cannot make: reported as ``skip``, with why, and never as ``pass``."""


def test_a_real_node_titled_by_vitest_is_labelled_as_vitest() -> None:
    """The live read, on a throwaway node process this test starts and ends itself (no
    network): node's ``process.title`` overwrites the argv the kernel hands back, which is what
    vitest does. Skipped, and said so, outside macOS or when node is not installed."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if sys.platform != "darwin":
        raise _Skip("live read not exercised: libproc is macOS only")
    if not node:
        raise _Skip("live read not exercised: node is not installed")
    folder = tempfile.mkdtemp(prefix="orbit-7c-")
    script = os.path.join(folder, "title.js")
    with open(script, "w") as handle:
        handle.write("process.title = process.argv[2]; console.log('ready'); setTimeout(() => {}, 8000);\n")
    table = procs.LibprocTable()
    for title, label in (("node (vitest 3)", "node vitest worker"), ("node (vitest)", "node vitest")):
        child = subprocess.Popen([node, script, title], stdout=subprocess.PIPE, text=True)
        try:
            assert child.stdout is not None and child.stdout.readline().strip() == "ready"
            argv, path = table.argv(child.pid), table.path(child.pid)
            assert argv is not None and argv[0] == title, argv
            assert capacity.label_for(argv, path) == label, (argv, capacity.label_for(argv, path))
        finally:
            child.terminate()
            child.wait(timeout=10)
    shutil.rmtree(folder, ignore_errors=True)


def test_dev_counts_keep_forty_labels_at_most() -> None:
    """A bound on what one pass hands on, kept by the largest footprints."""
    rows = _root(mb=1)
    for index in range(45):
        rows[200 + index] = _proc(100, 10 + index, ("node", f"/srv/t/tool{index:02d}.mjs"), NODE, after=100.0)
    counts = _snapshot(rows).dev_counts
    assert len(counts) == 40, len(counts)
    assert counts[0] == ("node tool44.mjs", 1, 54 * MIB) and counts[-1] == ("node tool05.mjs", 1, 15 * MIB), (counts[0], counts[-1])


def _sysctl_pair(ints: dict[str, int], strs: dict[str, str], asked: list[str] | None = None) -> dict[str, Any]:
    """The engine's two sysctl readers over plain data; *asked* records every name asked."""

    def as_int(name: str) -> int | None:
        if asked is not None:
            asked.append(name)
        return ints.get(name)

    def as_str(name: str) -> str | None:
        if asked is not None:
            asked.append(name)
        return strs.get(name)

    return {"sysctl_int": as_int, "sysctl_str": as_str}


# The build Mac's own answer (5 December 2026): two kinds of core, and neither is called
# efficiency. The fastest level is 0.
SUPER_MAC_INTS = {"hw.nperflevels": 2, "hw.perflevel0.logicalcpu": 6, "hw.perflevel1.logicalcpu": 12}
SUPER_MAC_STRS = {"hw.perflevel0.name": "Super", "hw.perflevel1.name": "Performance"}


def test_load15_and_the_kinds_of_core_reach_the_machine() -> None:
    """19.5 as joined (E1): the 15-minute load from the host sample, and the Mac's kinds of
    core under the Mac's OWN names, fastest first. The build Mac calls its levels Super (6)
    and Performance (12): printing '6 performance, 12 efficiency' would be two false words, so
    the names are read, never assumed. Read once per engine (the hardware does not change);
    the field sits last on Machine."""
    asked: list[str] = []
    engine = _engine(_root(), **_sysctl_pair(SUPER_MAC_INTS, SUPER_MAC_STRS, asked))
    machine = engine.sample().machine
    assert machine is not None
    assert machine.load15 == 3.25, machine
    assert machine.core_kinds == (("Super", 6), ("Performance", 12)), machine.core_kinds
    first = list(asked)
    engine.sample()
    assert asked == first, f"the kinds are read once per engine: {asked}"
    assert "hw.nperflevels" in first, first
    assert [f.name for f in fields(capacity.Machine)][-2:] == ["load15", "core_kinds"]
    assert not hasattr(machine, "cores_performance") and not hasattr(machine, "cores_efficiency")


def test_a_mac_with_one_kind_of_core_or_no_reader_has_no_kinds() -> None:
    """One kind says nothing a core count does not; a fixture with no reader reads nothing
    from this Mac. Both give (), drawn as nothing."""
    one = _engine(_root(), **_sysctl_pair({"hw.nperflevels": 1, "hw.perflevel0.logicalcpu": 8},
                                          {"hw.perflevel0.name": "Performance"})).sample().machine
    assert one is not None and one.core_kinds == (), one.core_kinds
    none = _engine(_root()).sample().machine
    assert none is not None and none.core_kinds == (), "no reader over a fixture"


def test_an_unread_or_odd_core_level_makes_the_whole_field_empty() -> None:
    """Never a guess, never a zero: any level whose name is unread, not 1 to 24 letters, or
    whose count is not a positive int empties the whole field rather than drawing a half."""
    cases = {
        "an unread name": ({}, {"hw.perflevel0.name": "Super"}),
        "a name with a digit": ({}, {"hw.perflevel1.name": "Perf2"}),
        "a name with a space": ({}, {"hw.perflevel1.name": "Perf ormance"}),
        "a name with a path": ({}, {"hw.perflevel1.name": "/work/orbit"}),
        "an empty name": ({}, {"hw.perflevel1.name": ""}),
        "a 25-letter name": ({}, {"hw.perflevel1.name": "P" * 25}),
        "a zero count": ({"hw.perflevel1.logicalcpu": 0}, {}),
        "a negative count": ({"hw.perflevel1.logicalcpu": -4}, {}),
        "an unread count": ({"hw.perflevel1.logicalcpu": None}, {}),
        "an unread level count": ({"hw.nperflevels": None}, {}),
    }
    for why, (ints_over, strs_over) in cases.items():
        ints = {**SUPER_MAC_INTS, **ints_over}
        strs = {**SUPER_MAC_STRS, **strs_over}
        if why == "an unread name":
            strs = {"hw.perflevel0.name": "Super"}
        ints = {k: v for k, v in ints.items() if v is not None}
        machine = _engine(_root(), **_sysctl_pair(ints, strs)).sample().machine
        assert machine is not None and machine.core_kinds == (), (why, machine.core_kinds)
    long_ok = _engine(_root(), **_sysctl_pair(SUPER_MAC_INTS, {**SUPER_MAC_STRS, "hw.perflevel1.name": "P" * 24})).sample()
    assert long_ok.machine is not None and long_ok.machine.core_kinds == (("Super", 6), ("P" * 24, 12)), "24 letters is kept"

    def boom(_name: str) -> str | None:
        raise OSError("sysctl failed at /work/orbit")

    raised = _engine(_root(), sysctl_int=lambda n: SUPER_MAC_INTS.get(n), sysctl_str=boom).sample().machine
    assert raised is not None and raised.core_kinds == (), "a reader that raises is unread"


def test_the_live_text_sysctl_is_bounded_and_the_engine_takes_it() -> None:
    """The live reader (read-only sysctl of this Mac): a short value is read, a value longer
    than the 64-byte buffer (``kern.version``, about 100 bytes) is unread rather than cut, an
    unknown name is unread; and an engine over the live table takes both readers itself."""
    if sys.platform != "darwin":
        return
    table = procs.LibprocTable()
    assert table._sysctl_str("kern.ostype") == "Darwin"
    assert table._sysctl_str("kern.version") is None, "longer than 64 bytes: unread, never a cut"
    assert table._sysctl_str("orbit.no.such.key") is None
    engine = capacity.CapacityEngine(table, self_pid=1)
    assert engine._sysctl_str is not None and engine._sysctl_int is not None
    fixture = _engine(_root())
    assert fixture._sysctl_str is None and fixture._sysctl_int is None, "a fixture never reads this Mac"


def test_an_unread_load15_is_none_never_zero() -> None:
    """The host sample writes 0.0 for all three loads when ``getloadavg`` fails: unknown,
    drawn as a dash."""
    machine = _engine(_root(), _host(load1=0.0, load5=0.0, load15=0.0)).sample().machine
    assert machine is not None and machine.load15 is None, machine
    low = _engine(_root(), _host(load1=0.5, load5=0.25, load15=0.0)).sample().machine
    assert low is not None and low.load15 == 0.0, "a real 0.0 beside two read averages is a reading"


# ---------------------------------------------------------------------------
# 5-7. The server rule and the cost
# ---------------------------------------------------------------------------


def _load(pid: int, kids: tuple[tuple[str, int | None, float | None, bool], ...]) -> capacity.SessionLoad:
    return capacity.SessionLoad(pid=pid, start_us=ROOT_START, name=f"orbit-{pid}", kids=kids)


def _capacity(*loads: capacity.SessionLoad) -> capacity.CapacitySnapshot:
    return capacity.CapacitySnapshot(sampled_at=1_000_100.0, sessions=tuple(loads))


def _rows(*pairs: tuple[int, str]) -> tuple[SimpleNamespace, ...]:
    return tuple(SimpleNamespace(pid=pid, session_id=sid) for pid, sid in pairs)


def test_the_server_rule_takes_early_children_and_mcp_labels_only() -> None:
    """Each branch of 19.1's rule, with the measured shape of this Mac: servers share the
    session's terminal (so a terminal is no reason to refuse one), a Bash shell can begin
    13 s after its root, and a server restarted later is known only by ``mcp`` in its label."""
    kids = (
        ("Python server.py", 100 * MIB, 0.5, True),  # early, with a terminal: a server
        ("railway", 8 * MIB, 30.0, True),  # at the edge of the window: a server
        ("node mcp-remote", 40 * MIB, 600.0, False),  # late, but mcp in its label: a server
        ("node late.mjs", 30 * MIB, 30.1, False),  # just past the window: not one
        ("zsh", 6 * MIB, 1.0, False),  # a shell, however early: not one
        ("-zsh", 6 * MIB, 1.0, True),  # a login shell: not one
        ("bash", 6 * MIB, 2.0, False),
        ("claude", 300 * MIB, 3.0, True),  # Claude Code under Claude Code: not one
        ("caffeinate", 1 * MIB, 0.2, True),  # a named helper: not one
        ("git", 2 * MIB, 0.4, False),
        ("rg", 2 * MIB, 0.6, False),
        ("node unread.mjs", 9 * MIB, None, False),  # no start read, no mcp: not one
    )
    cost = mcp.build(_capacity(_load(100, kids)), (), {}, now=5.0)
    assert sorted(k.label for k in cost.kinds) == ["Python server.py", "node mcp-remote", "railway"], cost.kinds
    assert not mcp.is_server("bash", 1.0) and mcp.is_server("node mcp-bridge.mjs", None)


def test_a_kind_in_several_sessions_is_one_line_with_its_sum() -> None:
    """Every session starts its own copy: one line per label says how many sessions run it,
    how many processes, and what they hold together."""
    server = ("Python server.py", 100 * MIB, 1.0, True)
    cost = mcp.build(
        _capacity(
            _load(100, (server, ("zsh", 6 * MIB, 20.0, False))),
            _load(200, (server, server)),
            _load(300, (server, ("railway", 8 * MIB, 0.5, True))),
            _load(400, (("zsh", 6 * MIB, 20.0, False),)),
        ),
        (),
        None,
        now=7.0,
    )
    assert [(k.label, k.sessions, k.procs, k.footprint) for k in cost.kinds] == [
        ("Python server.py", 3, 4, 400 * MIB),
        ("railway", 1, 1, 8 * MIB),
    ], cost.kinds
    assert (cost.sessions, cost.footprint, cost.built_at) == (3, 408 * MIB, 7.0), cost
    assert cost.sentence == "MCP servers: 5 in 3 sessions hold 408 MB", cost.sentence
    assert cost.kinds[0].text == "Python server.py · 3 sessions · 400 MB", "unknown calls are no figure: the tip says why"
    assert cost.schema == mcp.MCP_SCHEMA == "bswap.mcp/1"


def test_an_unread_footprint_is_a_dash_and_never_zero() -> None:
    """One copy whose memory could not be read makes the kind's and the total's figure unknown:
    a sum that silently drops it would understate what the servers hold."""
    cost = mcp.build(
        _capacity(_load(100, (("railway", 8 * MIB, 0.5, True),)), _load(200, (("railway", None, 0.5, True),))),
        (),
        None,
        now=1.0,
    )
    kind = cost.kinds[0]
    assert kind.footprint is None and cost.footprint is None, cost
    assert kind.text == "railway · 2 sessions · —", kind.text
    assert cost.sentence == "MCP servers: 2 in 2 sessions hold an unknown amount", cost.sentence


def test_no_server_at_all_gives_no_sentence() -> None:
    """A surface draws the sentence only when there is something to say."""
    cost = mcp.build(_capacity(_load(100, (("zsh", 6 * MIB, 20.0, False),))), (), {}, now=1.0)
    assert (cost.kinds, cost.sentence, cost.sessions) == ((), "", 0), cost
    assert mcp.build(None, (), {}, now=1.0).sentence == ""
    assert mcp.build(capacity.CapacitySnapshot(sampled_at=1.0, ok=False), (), {}, now=1.0).kinds == ()
    assert mcp.doctor_finding(cost) == ""


def test_a_canary_argv_path_or_environment_value_reaches_nothing() -> None:
    """A server's command line holds keys and URLs (``npx mcp-remote https://...?token=``):
    from the process table to the JSON, only its label travels."""
    rows = _root()
    rows[101] = _proc(
        100,
        50,
        ("npx", "mcp-remote", f"https://example.com/{CANARY}?token={CANARY}"),
        "/opt/node/bin/npx",
        after=1.0,
        env={"API_KEY": CANARY},
        cwd=f"/work/{CANARY}",
    )
    rows[102] = _proc(100, 40, ("node", f"/srv/{CANARY}/server.js", f"--key={CANARY}"), NODE, after=1.5)
    rows[103] = _proc(100, 30, (f"/opt/{CANARY}/bin/tool-mcp", CANARY), f"/opt/{CANARY}/bin/tool-mcp", after=2.0)
    snap = _snapshot(rows)
    cost = mcp.build(snap, _rows((100, "sess-a")), {"sess-a": {"tool": 3}}, now=1.0)
    assert len(cost.kinds) == 3, cost.kinds
    blob = json.dumps(mcp.to_json(cost)) + repr(cost) + mcp.doctor_finding(cost) + repr(_session(snap, 100).kids)
    assert CANARY not in blob, "a command line, a path or an environment value reached the output"
    control = json.dumps(mcp.to_json(cost)) + CANARY
    assert CANARY in control, "the canary check can fail"


# ---------------------------------------------------------------------------
# 8. The tool-call counter
# ---------------------------------------------------------------------------


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _record(request_id: str, epoch: float, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """One assistant record shaped like a Claude Code transcript line: one record per content
    block, every record of a request carrying the request's usage."""
    return {
        "type": "assistant",
        "requestId": request_id,
        "timestamp": _iso(epoch),
        "cwd": "/work/orbit",
        "message": {
            "id": f"msg_{request_id}",
            "role": "assistant",
            "model": "claude-fable-5-20260514",
            "content": blocks,
            "usage": {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 0},
        },
    }


def _use(tool: str, **input_: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{tool}_{len(input_)}", "name": tool, "input": input_}


def _write(path: Path, records: list[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")


def _drain(root: Path, store: AttributionStore, indexer: Indexer | None = None) -> Indexer:
    indexer = indexer or Indexer(
        projects_dir=root / "projects", state_path=root / "scan_state.json", lookback_days=30, pricing=DEFAULT_PRICING
    )
    indexer.set_attribution(True)
    for _ in range(40):
        result = indexer.scan_once()
        store.apply(indexer.take_attribution())
        if indexer.progress().complete and not result.files_read:
            return indexer
    raise AssertionError("index never completed")


def _covered_store(root: Path, today: str) -> AttributionStore:
    """A store that began counting the day before *today*, so *today* is a whole day of counts."""
    store = AttributionStore(path=root / "attribution.json", projects_dir=root / "projects")
    store.prune(today=(dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat())
    return store


def test_the_counter_counts_mcp_tool_names_per_session_and_server() -> None:
    """The count the finding rests on: every MCP tool-use block, including the second record of
    a request (which the token dedup drops), and a subagent's calls on its parent session."""
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        now = time.time()
        today = local_day_key(now)
        project = root / "projects" / "-work-orbit"
        _write(
            project / "sess-a.jsonl",
            [
                _record("r1", now, [_use("mcp__railway__deploy")]),
                _record("r1", now, [_use("mcp__railway__logs", service="web")]),  # same request
                _record("r2", now, [_use("Bash", command="ls"), _use("mcp__dia__click", ref="x")]),
            ],
        )
        _write(project / "sess-a" / "subagents" / "agent-a1.jsonl", [_record("r3", now, [_use("mcp__dia__read")])])
        _write(project / "sess-b.jsonl", [_record("r4", now, [_use("Read", file_path="/work/orbit/x")])])
        store = _covered_store(root, today)
        _drain(root, store)
        assert store.mcp_calls(today) == {"sess-a": {"railway": 2, "dia": 2}}, store.mcp_calls(today)
        store.save(force=True)
        again = AttributionStore(path=root / "attribution.json", projects_dir=root / "projects")
        again.load()
        assert again.mcp_calls(today) == {"sess-a": {"railway": 2, "dia": 2}}, "the counts survive a restart"


def test_the_counter_ignores_every_tool_that_is_not_mcp() -> None:
    """Only ``mcp__<server>__<tool>`` is an MCP tool; a built-in tool, a near miss or a name with
    no tool part is not, and must not become a server name."""
    for name in ("Bash", "mcp_railway__deploy", "mcp__railway", "mcp__railway__", "mcp____x", "Mcp__railway__x", None, 7):
        assert mcp_server(name) is None, name
    assert mcp_server("mcp__claude_ai_Google_Calendar__list") == "claude_ai_Google_Calendar"
    assert mcp_server("mcp__plugin_x_y__a__b") == "plugin_x_y"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        now = time.time()
        today = local_day_key(now)
        _write(
            root / "projects" / "-work-orbit" / "sess-c.jsonl",
            [_record("r1", now, [_use("Bash"), _use("mcp_railway__deploy"), _use("mcp__railway"), {"type": "text", "text": "mcp__railway__x"}])],
        )
        store = _covered_store(root, today)
        _drain(root, store)
        assert store.mcp_calls(today) == {}, store.mcp_calls(today)


def test_the_counter_never_reads_a_blocks_input() -> None:
    """A tool's input holds file contents, commands and secrets: nothing of it may reach the
    cache, even text shaped like an MCP tool's name."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        now = time.time()
        today = local_day_key(now)
        _write(
            root / "projects" / "-work-orbit" / "sess-d.jsonl",
            [
                _record("r1", now, [_use("Bash", name=f"mcp__{CANARY}__x", server=CANARY, command=CANARY)]),
                _record("r2", now, [_use("mcp__railway__deploy", token=CANARY, name=f"mcp__{CANARY}__y")]),
            ],
        )
        store = _covered_store(root, today)
        _drain(root, store)
        store.save(force=True)
        raw = (root / "attribution.json").read_text(encoding="utf-8")
        assert CANARY not in raw and CANARY not in repr(store.mcp_calls(today)), "a block's input reached the cache"
        assert store.mcp_calls(today) == {"sess-d": {"railway": 1}}, store.mcp_calls(today)
        assert '"mcp"' in raw and "railway" in raw, "control: the count itself is written"


def test_the_counter_replaces_a_files_counts_when_it_is_re_read() -> None:
    """A transcript at a new inode is read from byte 0: its calls replace what it counted
    before, the rule the tokens follow, or every restore doubles the figure."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        now = time.time()
        today = local_day_key(now)
        path = root / "projects" / "-work-orbit" / "sess-e.jsonl"
        _write(path, [_record("r1", now, [_use("mcp__railway__deploy")])])
        store = _covered_store(root, today)
        indexer = _drain(root, store)
        assert store.mcp_calls(today) == {"sess-e": {"railway": 1}}
        replacement = path.with_suffix(".new")
        _write(replacement, [_record("r5", now, [_use("mcp__railway__deploy")]), _record("r6", now, [_use("mcp__railway__logs")])])
        os.replace(replacement, path)
        _drain(root, store, indexer)
        assert store.mcp_calls(today) == {"sess-e": {"railway": 2}}, store.mcp_calls(today)


def test_the_counter_says_unknown_until_it_has_counted_a_whole_day() -> None:
    """The day counting begins holds only what was read after it began: a server called this
    morning would read as never called. Until the first whole day, and again after a clear
    (a rebuild, the off switch), the answer is None, not an empty mapping."""
    with tempfile.TemporaryDirectory() as tmp:
        store = AttributionStore(path=Path(tmp) / "attribution.json", projects_dir=Path(tmp))
        assert store.mcp_calls(DAY_1) is None
        store.prune(today=DAY_1)
        assert store.mcp_calls(DAY_1) is None, "the first day is partial"
        assert store.mcp_calls(DAY_2) == {}, "the next day is whole"
        store.prune(today=DAY_2)
        assert store.mcp_calls(DAY_2) == {}, "a later prune does not move the start"
        store.save(force=True)
        reloaded = AttributionStore(path=Path(tmp) / "attribution.json", projects_dir=Path(tmp))
        reloaded.load()
        assert reloaded.mcp_calls(DAY_2) == {}, "the start survives a restart"
        reloaded.clear()
        assert reloaded.mcp_calls(DAY_2) is None, "a clear starts counting again"


def test_the_counter_is_pruned_with_the_session_rows() -> None:
    """Kept inside the store's existing bound: two days, like the session rows."""
    with tempfile.TemporaryDirectory() as tmp:
        store = AttributionStore(path=Path(tmp) / "attribution.json", projects_dir=Path(tmp))
        store.prune(today=DAY_0)
        key = "claude\x1forbit\x1fsess-f"
        store.apply(AttributionPass(mcp_adds=((key, "sess-f", DAY_1, "railway", 3), (key, "sess-f", DAY_3, "railway", 4))))
        store.prune(today=DAY_3)
        assert store.mcp_calls(DAY_1) == {} and store.mcp_calls(DAY_3) == {"sess-f": {"railway": 4}}


PATH_CANARY = "/private/mcp-canary-7c"


def test_a_server_name_is_a_short_word_or_it_is_not_counted() -> None:
    """X7 of the wave 7 fix round: a tool name comes from a transcript, so its server part can
    hold anything a tool was named, a path among them. A server name is 1 to 64 letters, digits,
    dots, underscores and hyphens; any other is not counted and never stored, by the indexer, by
    a pass handed to the store, or by an older ``attribution.json`` that still holds one."""
    for name in (f"mcp__{PATH_CANARY}__x", "mcp__has space__x", "mcp__" + "a" * 65 + "__x", "mcp__ä__x",
                 "mcp__a:b__x", "mcp__a\x1fb__x", "mcp__a\nb__x"):
        assert mcp_server(name) is None, name
    assert mcp_server("mcp__" + "a" * 64 + "__x") == "a" * 64, "64 characters is a name"
    assert mcp_server("mcp__orbit-7c.v2_x__x") == "orbit-7c.v2_x"
    assert mcp_server("mcp__a__x") == "a", "one character is a name"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        now = time.time()
        today = local_day_key(now)
        _write(root / "projects" / "-work-orbit" / "sess-p.jsonl",
               [_record("r1", now, [_use(f"mcp__{PATH_CANARY}__read"), _use("mcp__railway__deploy")])])
        store = _covered_store(root, today)
        _drain(root, store)
        assert store.mcp_calls(today) == {"sess-p": {"railway": 1}}, store.mcp_calls(today)
        key = "claude\x1forbit\x1fsess-q"
        store.apply(AttributionPass(mcp_adds=((key, "sess-q", today, PATH_CANARY, 2), (key, "sess-q", today, "dia", 1))))
        assert store.mcp_calls(today) == {"sess-p": {"railway": 1}, "sess-q": {"dia": 1}}, store.mcp_calls(today)
        store.save(force=True)
        raw = (root / "attribution.json").read_text(encoding="utf-8")
        assert "mcp-canary" not in raw and "railway" in raw, raw
        doc = json.loads(raw)
        doc["mcp"][today][f"{key}\x1fsess-q\x1f{PATH_CANARY}"] = 5  # what the earlier build could write
        (root / "attribution.json").write_text(json.dumps(doc), encoding="utf-8")
        again = AttributionStore(path=root / "attribution.json", projects_dir=root / "projects")
        again.load()
        assert again.mcp_calls(today) == {"sess-p": {"railway": 1}, "sess-q": {"dia": 1}}, again.mcp_calls(today)
        again.save(force=True)
        assert "mcp-canary" not in (root / "attribution.json").read_text(encoding="utf-8"), "a stored bad name was kept"


def test_a_tool_use_record_without_a_usage_object_still_counts_its_calls() -> None:
    """X8 (b): the calls are the tool-use blocks of an assistant record; whether that record
    also carries a usage object is the token counter's business, not the call counter's."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        now = time.time()
        today = local_day_key(now)
        bare = _record("r1", now, [_use("mcp__railway__deploy")])
        del bare["message"]["usage"]
        _write(root / "projects" / "-work-orbit" / "sess-u.jsonl", [bare, _record("r2", now, [_use("mcp__dia__read")])])
        store = _covered_store(root, today)
        _drain(root, store)
        assert store.mcp_calls(today) == {"sess-u": {"railway": 1, "dia": 1}}, store.mcp_calls(today)


def _at(day: str, hour: int, minute: int = 0) -> float:
    date = dt.date.fromisoformat(day)
    return time.mktime((date.year, date.month, date.day, hour, minute, 0, 0, 0, -1))


def test_the_recent_calls_are_two_whole_days_or_unknown() -> None:
    """X8 (a): a session is idle when it called no MCP tool since yesterday, not since midnight:
    five minutes past midnight, yesterday's calls still count. Both days must be counted whole,
    or a session whose calls were not read would read as idle: an empty store pruned on day one
    and asked on day two (before anything was read) is unknown, not ``{}``."""
    with tempfile.TemporaryDirectory() as tmp:
        store = AttributionStore(path=Path(tmp) / "attribution.json", projects_dir=Path(tmp))
        assert store.mcp_calls_recent(_at(DAY_1, 12)) is None, "nothing counted yet"
        store.prune(today=DAY_1)
        assert store.mcp_calls_recent(_at(DAY_1, 12)) is None, "today is partial"
        assert store.mcp_calls_recent(_at(DAY_2, 12)) is None, "the reviewer's case: yesterday is partial"
        assert store.mcp_calls_recent(_at(DAY_3, 0, 5)) == {}, "day two and day three are both whole"
        key = "claude\x1forbit\x1fsess-g"
        store.apply(AttributionPass(mcp_adds=(
            (key, "sess-g", DAY_1, "dia", 7),       # the day before yesterday: not in the window
            (key, "sess-g", DAY_2, "railway", 3),   # yesterday
            (key, "agent-a1", DAY_2, "railway", 1),  # a subagent of it, yesterday
            (key, "sess-g", DAY_3, "railway", 2),   # today
            ("claude\x1forbit\x1fsess-h", "sess-h", DAY_2, "dia", 1),
        )))
        recent = store.mcp_calls_recent(_at(DAY_3, 0, 5))
        assert recent == {"sess-g": {"railway": 6}, "sess-h": {"dia": 1}}, recent
        assert store.mcp_calls(DAY_3) == {"sess-g": {"railway": 2}}, "one day is still one day"
        assert store.mcp_calls_recent(float("nan")) is None
        store.clear()
        assert store.mcp_calls_recent(_at(DAY_3, 12)) is None, "a clear starts counting again"
    with tempfile.TemporaryDirectory() as tmp:
        short = AttributionStore(path=Path(tmp) / "a.json", projects_dir=Path(tmp), session_keep_days=1)
        short.prune(today=DAY_0)
        assert short.mcp_calls_recent(_at(DAY_3, 12)) is None, "a store that keeps no yesterday cannot say"


# ---------------------------------------------------------------------------
# 9-11. The tie, the finding, the JSON
# ---------------------------------------------------------------------------


def test_a_kind_is_tied_to_a_server_whose_name_is_in_its_label() -> None:
    """``railway`` calls belong to the ``railway`` process: calls is every call since yesterday, and
    called_sessions how many of the sessions that run it made one."""
    server = ("railway", 8 * MIB, 0.5, True)
    cost = mcp.build(
        _capacity(_load(100, (server,)), _load(200, (server,)), _load(300, (server,))),
        _rows((100, "sess-a"), (200, "sess-b"), (300, "sess-c")),
        {"sess-a": {"railway": 4, "dia": 9}, "sess-z": {"railway": 2}},
        now=1.0,
    )
    kind = cost.kinds[0]
    assert (kind.calls, kind.called_sessions) == (6, 1), kind
    assert kind.text == "railway · 3 sessions · 24 MB · called in 1 since yesterday", kind.text
    assert kind.tip == "Tools of railway were called 6 times since yesterday, in 1 of the 3 sessions that run this server.", kind.tip


def test_an_untied_kind_has_no_call_figure_and_says_why() -> None:
    """``Python server.py`` names no server: a call count would be a guess. Unknown, with the
    reason, and the same when the counts are off; a word inside another word does not tie."""
    server = ("Python server.py", 100 * MIB, 0.5, True)
    sessions = _rows((100, "sess-a"))
    untied = mcp.build(_capacity(_load(100, (server, ("node media-server.mjs", MIB, 1.0, True)))), sessions, {"sess-a": {"dia": 5}}, now=1.0)
    for kind in untied.kinds:
        assert (kind.calls, kind.called_sessions) == (None, None), kind
        assert "call" not in kind.figure and "cannot be counted" in kind.tip, kind
    off = mcp.build(_capacity(_load(100, (("railway", MIB, 0.5, True),))), sessions, None, now=1.0).kinds[0]
    assert (off.calls, off.called_sessions) == (None, None) and "not known" in off.tip, off
    two = mcp.build(_capacity(_load(100, (("node railway-dia.mjs", MIB, 0.5, True),))), sessions, {"sess-a": {"railway": 1, "dia": 1}}, now=1.0).kinds[0]
    assert two.calls is None and "more than one" in two.tip, two


def test_a_session_with_no_known_id_leaves_called_sessions_unknown() -> None:
    """A root the fleet did not list has no session id: whether it called the server is not
    known, so the count of calling sessions is not given either (the total still is)."""
    server = ("railway", 8 * MIB, 0.5, True)
    kind = mcp.build(_capacity(_load(100, (server,)), _load(200, (server,))), _rows((100, "sess-a")), {"sess-a": {"railway": 3}}, now=1.0).kinds[0]
    assert (kind.calls, kind.called_sessions) == (3, None), kind
    assert kind.text == "railway · 2 sessions · 16 MB · 3 calls since yesterday", kind.text


def _kind(sessions: int, called: int | None, footprint: int | None = 300 * MIB, label: str = "railway") -> mcp.McpKind:
    return mcp.McpKind(label, sessions, sessions, footprint, called, None if called is None else called * 2, "", "", "", "")


def test_the_finding_fires_for_three_sessions_called_in_under_half() -> None:
    """The doctor says what an idle server holds and where it is switched off; it offers no
    action, because the panel never edits Claude Code's configuration."""
    cost = mcp.McpCost(built_at=1.0, kinds=(_kind(3, 1),))
    assert mcp.doctor_finding(cost) == (
        "MCP server railway runs in 3 sessions and holds 300 MB, but was called in 1 of them since yesterday: "
        "it can be switched off per project in Claude Code's own settings."
    ), mcp.doctor_finding(cost)
    many = mcp.McpCost(built_at=1.0, kinds=(_kind(4, 0, 100 * MIB, "small"), _kind(5, 2, 900 * MIB, "big")))
    assert mcp.doctor_finding(many).startswith("MCP server big runs in 5 sessions and holds 900 MB"), mcp.doctor_finding(many)


def test_the_finding_stays_quiet_below_three_sessions_at_half_or_when_unknown() -> None:
    """Two sessions is too few to call a habit; half is not under half; an unknown count is not
    a count of zero."""
    for kind in (_kind(2, 0), _kind(4, 2), _kind(3, 2), _kind(10, None)):
        assert mcp.doctor_finding(mcp.McpCost(built_at=1.0, kinds=(kind,))) == "", kind
    assert mcp.doctor_finding(None) == ""


SERVER_PY = ("Python server.py", 40 * MIB, 0.5, True)  # dia's shape: a label with no server name
RAILWAY = ("railway", 4 * MIB, 0.6, True)


def _ten_sessions() -> capacity.CapacitySnapshot:
    """Ten live sessions, each running the untied ``Python server.py`` (40 MB) and ``railway``
    (4 MB), and one session running no server at all (pid 1100), which never counts."""
    loads = [_load(100 * (n + 1), (SERVER_PY, RAILWAY)) for n in range(10)]
    loads.append(_load(1100, (("zsh", 6 * MIB, 20.0, False),)))
    return _capacity(*loads)


def _ids(count: int = 11) -> tuple[SimpleNamespace, ...]:
    return _rows(*[(100 * (n + 1), f"sess-{n}") for n in range(count)])


def test_idle_sessions_need_no_tie_between_a_server_and_its_calls() -> None:
    """E2 of the wave 7 join: the per-kind tie rarely works (dia runs as Python server.py, a
    label with no server name), yet whether a SESSION made any MCP call since yesterday needs no tie.
    Of the 10 sessions that run servers, 3 called some MCP tool (any server, even one whose
    process cannot be named): 7 called none, and their servers hold 7 x 44 MB. A session with
    no server is not counted; a session id with calls of zero is idle."""
    calls = {"sess-0": {"dia": 40}, "sess-1": {"railway": 1}, "sess-2": {"orbit": 2, "dia": 0}, "sess-3": {"dia": 0},
             "sess-10": {"dia": 9}, "sess-other": {"dia": 5}}
    cost = mcp.build(_ten_sessions(), _ids(), calls, now=1.0)
    assert cost.sessions == 10, cost
    assert (cost.idle_sessions, cost.idle_footprint) == (7, 7 * 44 * MIB), (cost.idle_sessions, cost.idle_footprint)
    out = mcp.to_json(cost)
    assert out is not None and (out["idle_sessions"], out["idle_footprint"]) == (7, 7 * 44 * MIB), out
    assert mcp.doctor_finding(cost) == (
        "MCP servers: 7 of the 10 sessions that run them called none since yesterday; those hold about 308 MB. "
        "A server can be switched off per project in Claude Code's own settings."
    ), mcp.doctor_finding(cost)


def test_idle_sessions_are_unknown_when_today_is_not_counted_or_a_session_has_no_id() -> None:
    """Never a guess: with today and yesterday not both counted whole there is no 'called none', and a session that
    runs a server but has no session id could have called anything, so the count is not given.
    An unread server footprint in an idle session leaves the count and drops the memory."""
    off = mcp.build(_ten_sessions(), _ids(), None, now=1.0)
    assert (off.idle_sessions, off.idle_footprint) == (None, None), off
    no_id = mcp.build(_ten_sessions(), _ids(9), {}, now=1.0)  # pid 1000 runs servers, has no id
    assert (no_id.idle_sessions, no_id.idle_footprint) == (None, None), no_id
    assert mcp.doctor_finding(off) == mcp.doctor_finding(no_id) == "", "an unknown is not a 'called none'"
    loads = [_load(100 * (n + 1), (SERVER_PY, RAILWAY)) for n in range(3)]
    loads.append(_load(400, (("Python server.py", None, 0.5, True),)))
    unread = mcp.build(_capacity(*loads), _ids(4), {"sess-0": {"dia": 1}}, now=1.0)
    assert (unread.idle_sessions, unread.idle_footprint) == (3, None), unread
    assert mcp.doctor_finding(unread) == (
        "MCP servers: 3 of the 4 sessions that run them called none since yesterday. "
        "A server can be switched off per project in Claude Code's own settings."
    ), mcp.doctor_finding(unread)
    unread_busy = mcp.build(_capacity(*loads), _ids(4), {"sess-3": {"dia": 1}}, now=1.0)
    assert (unread_busy.idle_sessions, unread_busy.idle_footprint) == (3, 3 * 44 * MIB), "the unread one called: not idle"


def test_the_idle_finding_needs_three_sessions_and_at_least_half_idle() -> None:
    """Two sessions is too few to call a habit; under half idle is ordinary use. Exactly half
    is enough. When the idle finding does not fire, the per-kind finding (a tied kind called in
    under half its sessions) still does, and with neither the doctor says nothing."""
    def build(sessions: int, busy: int, server: tuple[str, int, float, bool] = SERVER_PY) -> mcp.McpCost:
        loads = [_load(100 * (n + 1), (server,)) for n in range(sessions)]
        calls: dict[str, dict[str, int]] = {f"sess-{n}": {"dia": 1} for n in range(busy)}
        calls["sess-elsewhere"] = {"railway": 1}  # a session no longer live: ties railway's label
        return mcp.build(_capacity(*loads), _ids(sessions), calls, now=1.0)

    assert build(2, 0).idle_sessions == 2 and mcp.doctor_finding(build(2, 0)) == "", "two sessions"
    assert mcp.doctor_finding(build(4, 2)).startswith("MCP servers: 2 of the 4 sessions"), "exactly half fires"
    assert mcp.doctor_finding(build(5, 3)) == "", "2 of 5 idle is under half"
    tied = build(5, 3, RAILWAY)  # railway is tied, and only dia was called: railway in 0 of 5
    assert tied.idle_sessions == 2
    assert mcp.doctor_finding(tied).startswith("MCP server railway runs in 5 sessions"), mcp.doctor_finding(tied)


def test_a_kind_gives_its_names_and_its_figure_apart() -> None:
    """E5 of the wave 7 join: a native submenu row is (names, figure): when it is too wide the
    names are cut first and the figure kept whole, so the memory and the calls survive. text is
    exactly names + ' · ' + figure in every state the builder makes: calls counted per session,
    a total only, calls unknown, memory unread."""
    dot = " " + chr(183) + " "
    rail = ("railway", 8 * MIB, 0.5, True)
    counted = mcp.build(_capacity(_load(100, (rail,)), _load(200, (rail,))), _rows((100, "a"), (200, "b")),
                        {"a": {"railway": 3}}, now=1.0).kinds[0]
    total = mcp.build(_capacity(_load(100, (rail,)), _load(200, (rail,))), _rows((100, "a")),
                      {"a": {"railway": 3}}, now=1.0).kinds[0]
    unknown = mcp.build(_capacity(_load(100, (SERVER_PY,))), _rows((100, "a")), {"a": {"dia": 3}}, now=1.0).kinds[0]
    unread = mcp.build(_capacity(_load(100, (("railway", None, 0.5, True),))), (), None, now=1.0).kinds[0]
    expected = {
        "per session": (counted, "railway · 2 sessions", "16 MB · called in 1 since yesterday"),
        "total only": (total, "railway · 2 sessions", "16 MB · 3 calls since yesterday"),
        "calls unknown": (unknown, "Python server.py · 1 session", "40 MB"),
        "memory unread": (unread, "railway · 1 session", "—"),
    }
    for why, (kind, names, figure) in expected.items():
        assert (kind.names, kind.figure) == (names, figure), (why, kind.names, kind.figure)
        assert kind.text == kind.names + dot + kind.figure, (why, kind.text)


def test_to_json_is_an_allow_list() -> None:
    """``--json`` and ``room.json`` carry exactly these keys: a field added to the dataclass
    later is not published until it is named here."""
    cost = mcp.build(_capacity(_load(100, (("railway", 8 * MIB, 0.5, True),))), _rows((100, "sess-a")), {"sess-a": {"railway": 1}}, now=9.0)
    out = mcp.to_json(cost)
    assert out is not None and sorted(out) == [
        "built_at", "footprint", "idle_footprint", "idle_sessions", "kinds", "schema", "sentence", "sessions"], out
    assert (out["idle_sessions"], out["idle_footprint"]) == (0, 0), out
    assert sorted(out["kinds"][0]) == ["called_sessions", "calls", "footprint", "label", "procs", "sessions", "text", "tip"]
    assert out["schema"] == "bswap.mcp/1" and out["kinds"][0]["footprint"] == 8 * MIB and out["built_at"] == 9.0
    assert json.loads(json.dumps(out)) == out
    assert mcp.to_json(None) is None
    assert [f.name for f in fields(mcp.McpKind)] == [
        "label", "sessions", "procs", "footprint", "called_sessions", "calls", "text", "tip", "names", "figure"]
    assert [f.name for f in fields(mcp.McpCost)] == [
        "built_at", "kinds", "footprint", "sessions", "sentence", "schema", "idle_sessions", "idle_footprint"]


def _tests() -> list[tuple[str, Any]]:
    items = [(name, value) for name, value in globals().items() if name.startswith("test_") and callable(value)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def main() -> int:
    failures: list[str] = []
    skipped: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except _Skip as why:
            skipped.append(name)
            print(f"skip  {name}  ({why})")
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    passed = total - len(failures) - len(skipped)
    print(f"\n{passed} passed, {len(failures)} failed, {len(skipped)} skipped, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
