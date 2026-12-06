"""The Capacity engine, phase 0: attribution, states with windows, runaways, the self check.

``SPEC-CAPACITY.md`` is the design record; ``tests/test_capacity_contract.py`` pins the
public shapes and the headroom arithmetic. This module pins the behaviour behind them:

===  ==================================================================  ======================================
 1   memory is footprint, not resident size (E1, trap 2.1)               test_e1_memory_is_footprint_not_resident
 2   the panel is the large compressed process, never a tool row (E2)    test_e2_the_panel_is_the_large_compressed_process_and_never_a_row
 3   the short name is not the tool (E4, trap 2.5)                       test_e4_the_short_name_is_not_the_tool
 4   holders are ranked by footprint, by whole tree (E7)                 test_e7_holders_are_ranked_by_whole_tree_footprint
 5   attribution is tree first, then job label, then path (E8, 4.3)      test_e8_*
 6   every state has a window to raise and a looser one to clear (3.2)   test_state_*
 7   an hour of steady pressure raises nothing (trap 2.10, E12)          test_an_hour_at_steady_pressure_stays_calm
 8   the vitest curve raises an alarm (4.6)                              test_the_vitest_curve_*
 9   the self check trips after three passes and clears after one (4.9)  test_the_self_check_*
10   the engine's memory stays bounded under pid churn                    test_ten_thousand_exited_pids_leave_the_engine_small
===  ==================================================================  ======================================

Fixtures are :class:`~cc_usage_widget.procs.StaticTable` subclasses with synthetic names; no
test reads or signals another live process. Design numbers are written here as literals,
never read from the module under test. Every clock is injected.

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_capacity_engine.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, procs  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CANARY = "CAPACITY_CANARY_9F4_do_not_leak"
CLAUDE = "/work/tools/claude/versions/2.1.336"
NODE = "/opt/node/bin/node"
SETTINGS = {"capacity_reserve_gb": 4, "capacity_notify_left": 2, "capacity_self_cap_mb": 1024}


def _proc(ppid: int, footprint_mb: float, argv: tuple[str, ...], path: str, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(
        ppid=ppid,
        uid=UID,
        ruid=UID,
        footprint=int(footprint_mb * MIB),
        resident=int(footprint_mb * MIB) // 2,
        argv=argv,
        path=path,
        cwd="/work/orbit",
    )
    row.update(over)
    return row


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


def _table(rows: dict[int, dict[str, Any]], host: HostSample | None = None) -> StaticTable:
    for pid, row in rows.items():
        row.setdefault("start_us", 5_000_000 + pid)
    return StaticTable(rows, host or _host())


class _Recording(StaticTable):
    """Records every environment read, to prove which processes and keys are read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.env_reads: list[tuple[int, str]] = []

    def env_value(self, pid: int, key: str) -> str | None:
        self.env_reads.append((pid, key))
        return super().env_value(pid, key)


class Sim:
    """A Mac over time: a mutable process table and a host whose CPU tick counters advance
    with the clock. ``n`` sets the headroom figure directly (one 500 MB seat, 4 GB reserve)."""

    def __init__(self, rows: dict[int, dict[str, Any]] | None = None, *, self_pid: int = 1, **host: Any) -> None:
        self.t = 1_000_000.0
        self.idle_ticks = 0
        self.total_ticks = 0
        self.h: dict[str, Any] = dict(
            n=6, swap=8 * GIB, pressure=procs.PRESSURE_NORMAL, thermal="nominal", load5=4.0, idle=0.5
        )
        self.h.update(host)
        self.rows = rows if rows is not None else {100: _proc(50, 500, ("claude",), CLAUDE)}
        self.table = StaticTable({}, None)
        self.table.host = self._host  # type: ignore[method-assign]
        self.engine = capacity.CapacityEngine(self.table, clock=lambda: self.t, self_pid=self_pid)
        self.settings = dict(SETTINGS)
        self.sessions: list[Any] = []

    def _host(self) -> HostSample:
        n = self.h["n"]
        return _host(
            free=0,
            purgeable=0,
            file_backed=4 * GIB + n * 500 * MIB + 100 * MIB,
            swap_used=int(self.h["swap"]),
            pressure=self.h["pressure"],
            thermal=self.h["thermal"],
            load5=self.h["load5"],
            cpu_idle_ticks=self.idle_ticks,
            cpu_total_ticks=self.total_ticks,
        )

    def step(self, seconds: float = 10, **change: Any) -> capacity.CapacitySnapshot:
        self.h.update(change)
        self.t += seconds
        ticks = int(seconds * 100 * 18)
        self.total_ticks += ticks
        self.idle_ticks += int(ticks * self.h["idle"])
        for pid, row in self.rows.items():
            row.setdefault("start_us", 5_000_000 + pid)
        self.table._procs = {int(pid): dict(row) for pid, row in self.rows.items()}  # noqa: SLF001
        return self.engine.sample(self.sessions, self.settings)

    def run(self, seconds: float, every: float = 10, **change: Any) -> list[capacity.CapacitySnapshot]:
        self.h.update(change)
        return [self.step(every) for _ in range(int(seconds // every))]


# ---------------------------------------------------------------------------
# Evidence rows (SPEC section 1)
# ---------------------------------------------------------------------------


def test_e1_memory_is_footprint_not_resident() -> None:
    """E1 / trap 2.1: resident size leaves out compressed and swapped pages. A session whose
    processes are mostly compressed shows a small resident figure and a large footprint, and
    every memory figure must be the footprint (resident is kept only to show the compressed share)."""
    table = _table(
        {
            100: _proc(50, 900, ("claude",), CLAUDE, resident=150 * MIB),
            101: _proc(100, 700, ("node", "/opt/mcp/server.js"), NODE, resident=100 * MIB),
            300: _proc(1, 4096, ("/Applications/Cursor.app/Contents/MacOS/Cursor",), "/Applications/Cursor.app/Contents/MacOS/Cursor", resident=512 * MIB),
        }
    )
    snap = capacity.CapacityEngine(table, clock=lambda: 1.0, self_pid=1).sample(settings=SETTINGS)
    assert snap.ok and snap.machine is not None
    assert snap.machine.wanted == (900 + 700 + 4096) * MIB, snap.machine.wanted
    session = snap.sessions[0]
    assert (session.footprint, session.resident) == (1600 * MIB, 250 * MIB), session
    assert snap.per_session == 1600 * MIB, snap.per_session
    assert [(t.key, t.footprint, t.resident) for t in snap.tools] == [("cursor", 4096 * MIB, 512 * MIB)], snap.tools


def test_e2_the_panel_is_the_large_compressed_process_and_never_a_row() -> None:
    """E2: the panel held 9,015 MB of footprint with about 200 MB resident, and its framework
    interpreter lives in a ``Python.app`` bundle, so path grouping lists it as a 9 GB "other app".
    The panel is found by its own pid, or (from a CLI process) by the pid the CLI names or by its
    launchd job label, and is never a tool row; its weight is ``self_footprint``, one figure."""
    python = "/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python"
    rows = {
        700: _proc(1, 9015, (python, "-m", "cc_usage_widget"), python, resident=200 * MIB),
        701: _proc(700, 6, ("/usr/bin/security", "find-generic-password"), "/usr/bin/security"),
        900: _proc(1, 1200, ("/Applications/Orbit Browser.app/Contents/MacOS/Orbit",), "/Applications/Orbit Browser.app/Contents/MacOS/Orbit"),
    }
    # In the panel: its own pid says so (no label needed).
    snap = capacity.CapacityEngine(_table(rows), clock=lambda: 1.0, self_pid=700).sample(settings=SETTINGS)
    assert snap.self_footprint == 9015 * MIB, snap.self_footprint
    assert [g.label for g in snap.other_apps] == ["Orbit Browser"], snap.other_apps
    assert snap.tools == (), snap.tools
    assert snap.machine is not None and snap.machine.wanted == (9015 + 6 + 1200) * MIB
    # In the CLI (another process): the job label says so, read only for the launchd-parented panel.
    cli = dict(rows)
    cli[700] = dict(rows[700], env={"XPC_SERVICE_NAME": "com.cc-usage-widget"})
    cli[800] = _proc(1, 40, ("bswap", "capacity"), "/work/bin/bswap")
    table = _Recording(cli, _host())
    for pid, row in cli.items():
        row.setdefault("start_us", 5_000_000 + pid)
    # The CLI names the panel by the pid in its lock: the panel's size is reported, not the CLI's own.
    snap = capacity.CapacityEngine(table, clock=lambda: 1.0, self_pid=700).sample(settings=SETTINGS)
    assert [g.label for g in snap.other_apps] == ["Orbit Browser"], snap.other_apps
    assert snap.self_footprint == 9015 * MIB, snap.self_footprint
    # With no lock to read (self_pid 0) the job label alone still keeps the panel out of the rows,
    # and no size is invented for it. A CLI that passed nothing would be taken for the panel itself:
    once = capacity.collect_once(settings=SETTINGS, table=table, cpu_window=0.0, self_pid=0)
    assert [g.label for g in once.other_apps] == ["Orbit Browser"] and once.self_footprint == 0, once
    wrong = capacity.collect_once(settings=SETTINGS, table=_Recording(cli, _host()), cpu_window=0.0)
    assert wrong.self_footprint == 0, "the fixture has no row for this test process"
    mine = capacity.CapacityEngine(table, clock=lambda: 1.0, self_pid=800).sample(settings=SETTINGS)
    assert mine.self_footprint == 40 * MIB, "a CLI that names itself reports its own 40 MB as the panel's"
    # The quick form is one pass: no wait, and the CPU share is unread rather than guessed.
    naps: list[float] = []
    quick = capacity.collect_once(settings=SETTINGS, table=table, sleep=naps.append, self_pid=700, passes=1)
    assert naps == [] and quick.machine is not None and quick.machine.cpu_busy_pct is None, (naps, quick.machine)
    slow = capacity.collect_once(settings=SETTINGS, table=table, sleep=naps.append, self_pid=700)
    assert naps == [0.5] and slow.self_footprint == 9015 * MIB, naps
    assert all(key == "XPC_SERVICE_NAME" for _pid, key in table.env_reads), table.env_reads
    assert all(cli[pid]["ppid"] == 1 for pid, _key in table.env_reads), table.env_reads


def test_e4_the_short_name_is_not_the_tool() -> None:
    """E4: the CLI's kernel short name is its version file's name (``2.1.336``). It is found by
    ``argv[0]`` or its path; a process the kernel merely calls ``claude`` is not a session; and a
    ``claude -p`` child of a session is the outer session's, not a second seat."""
    table = _table(
        {
            100: _proc(50, 600, ("claude",), CLAUDE, comm="2.1.336"),
            101: _proc(100, 300, ("claude", "-p", "summarise"), CLAUDE, comm="2.1.336"),
            200: _proc(50, 700, ("/work/bin/claude-notes",), "/work/bin/claude-notes", comm="claude"),
        }
    )
    snap = capacity.CapacityEngine(table, clock=lambda: 1.0, self_pid=1).sample(settings=SETTINGS)
    assert [(s.pid, s.procs, s.footprint) for s in snap.sessions] == [(100, 2, 900 * MIB)], snap.sessions


def test_e7_holders_are_ranked_by_whole_tree_footprint() -> None:
    """E7: on the evidence Mac a browser (20.6 GB over 59 processes) was the largest holder,
    then Antigravity (its language server alone 8.8 GB), the panel, the container VM, ChatGPT
    with Codex, and the Claude desktop app. Tools are ranked by tree footprint with the largest
    member named; the browser is an "other app" because it is not an AI tool; the panel is not
    listed at all."""
    browser = "/Applications/Orbit Browser.app/Contents/MacOS/Orbit"
    helper = "/Applications/Orbit Browser.app/Contents/Frameworks/Orbit Helper.app/Contents/MacOS/Orbit Helper"
    ag = "/Applications/Antigravity.app/Contents/MacOS/Antigravity"
    ls = "/Applications/Antigravity.app/Contents/Resources/bin/language_server_macos_arm"
    vm = "/System/Library/Frameworks/Virtualization.framework/XPCServices/com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine"
    rows: dict[int, dict[str, Any]] = {
        5000: _proc(1, 1400, ("/Applications/Claude.app/Contents/MacOS/Claude",), "/Applications/Claude.app/Contents/MacOS/Claude"),
        1000: _proc(1, 600, (browser,), browser),
        2000: _proc(1, 2000, (ag,), ag),
        2001: _proc(2000, 8.8 * 1024, (ls,), ls),
        2002: _proc(2000, 2200, (ag,), ag),
        3000: _proc(1, 4.5 * 1024, (vm,), vm),
        4000: _proc(1, 1400, ("/Applications/ChatGPT.app/Contents/MacOS/ChatGPT",), "/Applications/ChatGPT.app/Contents/MacOS/ChatGPT"),
        4001: _proc(4000, 2000, ("codex", "app-server"), "/Applications/ChatGPT.app/Contents/Resources/codex"),
        700: _proc(1, 9015, ("python3",), "/opt/python/bin/python3"),
    }
    for index in range(58):  # 58 helpers of 345 MB: 20 GB with the main process
        rows[1001 + index] = _proc(1000, 345, (helper,), helper)
    snap = capacity.CapacityEngine(_table(rows), clock=lambda: 1.0, self_pid=700).sample(settings=SETTINGS)
    assert [t.key for t in snap.tools] == ["antigravity", "container_vm", "chatgpt_codex", "claude_desktop"], snap.tools
    antigravity = snap.tools[0]
    assert antigravity.footprint == int((2000 + 8.8 * 1024 + 2200) * MIB), antigravity.footprint
    assert antigravity.top is not None and antigravity.top.label == "language_server_macos_arm", antigravity.top
    assert snap.tools[2].footprint == 3400 * MIB and snap.tools[2].procs == 2, snap.tools[2]
    assert [(g.label, g.procs, g.footprint) for g in snap.other_apps] == [("Orbit Browser", 59, (600 + 58 * 345) * MIB)]


def test_e8_codex_inside_chatgpt_is_one_group_and_owns_its_agents_children() -> None:
    """E8: Codex runs from inside ChatGPT.app, and a Codex agent's children (a deploy CLI) run
    from outside the bundle. Path grouping split them; the tree puts all of it in ONE
    ``chatgpt_codex`` group. A launchd-parented helper carrying a ``com.openai.`` job label is
    the same group although its path is elsewhere."""
    chatgpt = "/Applications/ChatGPT.app/Contents/MacOS/ChatGPT"
    codex = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    rows = {
        4000: _proc(1, 1400, (chatgpt,), chatgpt),
        4001: _proc(4000, 1500, (codex, "app-server"), codex),
        4002: _proc(4001, 200, ("node", "/work/orbit/node_modules/.bin/deployer"), NODE),
        4003: _proc(4002, 120, ("node", "/work/orbit/node_modules/.bin/deployer", "worker"), NODE),
        4004: _proc(4002, 120, ("node", "/work/orbit/node_modules/.bin/deployer", "worker"), NODE),
        4100: _proc(1, 300, ("/opt/openai/bin/sync-helper",), "/opt/openai/bin/sync-helper", env={"XPC_SERVICE_NAME": "com.openai.sync-helper"}),
        4101: _proc(4100, 60, ("node", "/opt/openai/lib/agent.js"), NODE),
        4200: _proc(1, 100, ("/opt/other/bin/daemon",), "/opt/other/bin/daemon", env={"XPC_SERVICE_NAME": "application.com.example.orbit.1234"}),
        4300: _proc(50, 80, ("/opt/other/bin/tool",), "/opt/other/bin/tool", env={"XPC_SERVICE_NAME": "com.openai.not-read"}),
    }
    table = _Recording(rows, _host())
    for pid, row in rows.items():
        row.setdefault("start_us", 5_000_000 + pid)
    snap = capacity.CapacityEngine(table, clock=lambda: 1.0, self_pid=1).sample(settings=SETTINGS)
    groups = {t.key: t for t in snap.tools}
    assert list(groups) == ["chatgpt_codex"], snap.tools
    assert (groups["chatgpt_codex"].procs, groups["chatgpt_codex"].footprint) == (7, (1400 + 1500 + 200 + 120 + 120 + 300 + 60) * MIB)
    # The environment was read for launchd-parented tree tops only, and only the one key.
    assert table.env_reads and all(key == "XPC_SERVICE_NAME" for _pid, key in table.env_reads), table.env_reads
    assert {pid for pid, _key in table.env_reads} <= {4100, 4200}, table.env_reads


def test_e8_a_tools_own_browser_is_the_tools_and_an_app_alone_is_an_app() -> None:
    """E8: Antigravity started its own copy of a browser, which path grouping counted under
    the browser. A browser a tool started belongs to the tool; the same browser started by
    launchd on its own is another app, listed once its tree holds 1 GB."""
    ag = "/Applications/Antigravity.app/Contents/MacOS/Antigravity"
    ls = "/Applications/Antigravity.app/Contents/Resources/bin/language_server_macos_arm"
    browser = "/Applications/Orbit Browser.app/Contents/MacOS/Orbit"
    rows = {
        2000: _proc(1, 800, (ag,), ag),
        2001: _proc(2000, 3000, (ls,), ls),
        2002: _proc(2001, 900, (browser, "--headless"), browser),
        2003: _proc(2002, 700, (browser, "--type=renderer"), browser),
        3000: _proc(1, 700, (browser,), browser),
        3001: _proc(3000, 400, (browser, "--type=renderer"), browser),
        3100: _proc(1, 900, ("/Applications/Small Notes.app/Contents/MacOS/Notes",), "/Applications/Small Notes.app/Contents/MacOS/Notes"),
    }
    snap = capacity.CapacityEngine(_table(rows), clock=lambda: 1.0, self_pid=1).sample(settings=SETTINGS)
    assert [(t.key, t.procs, t.footprint) for t in snap.tools] == [("antigravity", 4, 5400 * MIB)], snap.tools
    assert [(g.label, g.procs, g.footprint) for g in snap.other_apps] == [("Orbit Browser", 2, 1100 * MIB)], snap.other_apps


def test_e8_a_command_line_tool_is_a_root_even_inside_another_app() -> None:
    """Trap 2.5: a tool is recognised by its argv as well as its bundle. Codex installed from
    npm runs as ``node .../codex.js`` inside a terminal app's tree, and Gemini CLI as
    ``node .../bin/gemini``; each is its own tool root, so neither is counted as the terminal."""
    term = "/Applications/Orbit Term.app/Contents/MacOS/OrbitTerm"
    rows = {
        6000: _proc(1, 200, (term,), term),
        6001: _proc(6000, 10, ("-zsh",), "/bin/zsh"),
        6002: _proc(6001, 900, ("node", "/opt/lib/node_modules/@openai/codex/bin/codex.js"), NODE),
        6003: _proc(6002, 300, ("node", "/work/orbit/node_modules/.bin/vitest"), NODE),
        6004: _proc(6001, 700, ("node", "/opt/lib/node_modules/gemini-cli/bin/gemini"), NODE),
    }
    snap = capacity.CapacityEngine(_table(rows), clock=lambda: 1.0, self_pid=1).sample(settings=SETTINGS)
    assert [(t.key, t.footprint) for t in snap.tools] == [("chatgpt_codex", 1200 * MIB), ("gemini_cli", 700 * MIB)], snap.tools


def test_e8_what_is_left_goes_by_path_and_by_the_nearest_tool_in_the_tree() -> None:
    """SPEC 4.3: with no tool root and no job label, the executable path decides, nearest
    first: a container backend helper (inside the Docker bundle, not its main executable) and
    the process it started outside the bundle are the container VM, not an app called Docker."""
    backend = "/Applications/Docker.app/Contents/Resources/bin/com.docker.backend"
    rows = {
        3000: _proc(1, 900, (backend,), backend),
        3001: _proc(3000, 300, ("/opt/net/bin/vpnkit",), "/opt/net/bin/vpnkit"),
    }
    snap = capacity.CapacityEngine(_table(rows), clock=lambda: 1.0, self_pid=1).sample(settings=SETTINGS)
    assert [(t.key, t.kind, t.procs, t.footprint) for t in snap.tools] == [("container_vm", "vm", 2, 1200 * MIB)], snap.tools
    assert snap.other_apps == (), snap.other_apps


# ---------------------------------------------------------------------------
# States with windows (SPEC 3.2, trap 2.10)
# ---------------------------------------------------------------------------


def _first(snaps: list[capacity.CapacitySnapshot], state: str, present: bool = True) -> int | None:
    """Index of the first pass where ``state`` holds (or, with ``present=False``, does not)."""
    for index, snap in enumerate(snaps):
        if (state in snap.states) == present:
            return index
    return None


def test_state_few_left_needs_a_minute_and_clears_two_above_for_two_minutes() -> None:
    """Few left: N at or under ``capacity_notify_left`` (2) for one minute; clears only at
    N >= 4 for two minutes, so N wobbling between 2 and 3 does not flap."""
    sim = Sim(n=6)
    sim.step()
    snaps = sim.run(90, n=2)
    assert _first(snaps, capacity.STATE_FEW_LEFT) == 6, [s.states for s in snaps]  # 60 s after the first low pass
    assert snaps[5].state == capacity.STATE_CALM
    held = sim.run(600, n=3)
    assert all(capacity.STATE_FEW_LEFT in s.states for s in held), "N = 3 is inside the band and must not clear"
    clearing = sim.run(200, n=4)
    assert _first(clearing, capacity.STATE_FEW_LEFT, present=False) == 12, [s.states for s in clearing]
    # SPEC 12.7: the sentence uses the figure shown, the lowest reading of the last 180 s (3),
    # while the state steps on this pass's own reading (4).
    assert clearing[0].headroom_now == 4 and clearing[0].headroom == 3, (clearing[0].headroom_now, clearing[0].headroom)
    assert clearing[0].reason.startswith("Only room for 3 more sessions of about 500 MB"), clearing[0].reason


def test_state_critical_needs_thirty_seconds_and_two_minutes_below() -> None:
    """Critical: pressure critical for 30 s; clears after two minutes below it. The headroom
    token becomes ``mem!``."""
    sim = Sim()
    sim.step()
    snaps = sim.run(60, every=5, pressure=procs.PRESSURE_CRITICAL)
    assert _first(snaps, capacity.STATE_CRITICAL) == 6, [s.states for s in snaps]  # 30 s at 5 s a pass
    assert capacity.headroom_token(snaps[6]) == "mem!"
    clearing = sim.run(200, every=10, pressure=procs.PRESSURE_WARNING)
    assert _first(clearing, capacity.STATE_CRITICAL, present=False) == 12, [s.states for s in clearing]
    assert clearing[0].reason.startswith("Memory pressure was critical"), clearing[0].reason
    unknown = Sim()
    unknown.step(pressure=procs.PRESSURE_CRITICAL)
    assert all(capacity.STATE_CRITICAL in s.states for s in unknown.run(300, pressure=0)), "unknown is not below"


def test_state_heat_needs_a_minute_and_two_minutes_of_nominal_or_fair() -> None:
    sim = Sim()
    sim.step()
    snaps = sim.run(90, thermal="heavy")
    assert _first(snaps, capacity.STATE_HEAT) == 6, [s.states for s in snaps]
    assert snaps[6].reason == "The Mac is running hot: thermal pressure is heavy.", snaps[6].reason
    clearing = sim.run(200, thermal="moderate")
    assert _first(clearing, capacity.STATE_HEAT, present=False) == 12, [s.states for s in clearing]


def test_state_swapping_on_a_gigabyte_of_growth_inside_ten_minutes() -> None:
    """Swapping: swap grew by 1 GB or more inside ten minutes. 0.9 GB does not; 1.2 GB spread
    over twenty minutes (0.6 GB per ten) does not; 1.1 GB in nine minutes does. It clears after
    ten minutes without growth and two minutes of normal pressure."""
    slow = Sim()
    slow.step()
    ramp = [slow.step(60, swap=8 * GIB + (i + 1) * int(1.2 * GIB) // 20) for i in range(20)]
    assert all(capacity.STATE_SWAPPING not in s.states for s in ramp), [s.machine.swap_growth_10min for s in ramp]
    small = Sim()
    small.step()
    snaps = [small.step(60, swap=8 * GIB + (i + 1) * int(0.9 * GIB) // 9) for i in range(9)]
    assert all(capacity.STATE_SWAPPING not in s.states for s in snaps)
    sim = Sim()
    sim.step()
    snaps = [sim.step(60, swap=8 * GIB + (i + 1) * int(1.1 * GIB) // 9) for i in range(9)]
    assert _first(snaps, capacity.STATE_SWAPPING) == 8, [s.machine.swap_growth_10min for s in snaps]
    assert snaps[8].machine is not None and snaps[8].machine.swap_growth_10min >= GIB
    assert snaps[8].reason.startswith("Swap grew 1.1 GB in the last 10 minutes"), snaps[8].reason
    # Clearing: a 1.2 GB jump in one minute, then flat swap and normal pressure. The rise stays
    # inside the ten-minute window until the last reading before the jump is ten minutes old:
    # the jump came 60 s after it, so flat pass 18 (at 30 s a pass, 570 s after the jump) clears.
    jump = Sim()
    jump.run(660, every=60)
    raised = jump.step(60, swap=9 * GIB + 200 * MIB)
    assert raised.states == (capacity.STATE_SWAPPING,), raised.states
    flat = jump.run(900, every=30)
    gone = _first(flat, capacity.STATE_SWAPPING, present=False)
    assert gone == 18, (gone, [s.machine.swap_growth_10min for s in flat])
    # Pressure that is not normal holds it even when swap is flat.
    held = Sim()
    held.step()
    held.run(540, every=60, swap=8 * GIB)
    held.step(60, swap=9 * GIB + 200 * MIB)
    after = held.run(1800, every=30, pressure=procs.PRESSURE_WARNING)
    assert all(capacity.STATE_SWAPPING in s.states for s in after), "warning pressure must hold swapping"


def test_state_swapping_on_five_minutes_of_warning_with_few_left() -> None:
    """The second way in: pressure warning for five minutes WHILE N is at or under the
    threshold. Warning with room left is not swapping (that is the evidence Mac all day)."""
    sim = Sim(n=2)
    sim.step()
    snaps = sim.run(400, pressure=procs.PRESSURE_WARNING)
    assert _first(snaps, capacity.STATE_SWAPPING) == 30, [s.states for s in snaps]  # 300 s after pass 0
    assert snaps[30].states == (capacity.STATE_SWAPPING, capacity.STATE_FEW_LEFT), snaps[30].states
    assert snaps[30].reason.startswith("Memory pressure has read warning with room for 2 more sessions"), snaps[30].reason
    roomy = Sim(n=4)
    roomy.step()
    assert all(capacity.STATE_SWAPPING not in s.states for s in roomy.run(1800, pressure=procs.PRESSURE_WARNING))


def test_state_cpu_needs_load_and_five_minutes_under_ten_percent_idle() -> None:
    """CPU: the 5-minute load at 1.5 times the cores (27 on 18) AND under 10 % idle over those
    five minutes. A load of 40 with 30 % idle is a busy Mac, not a saturated one."""
    busy = Sim(load5=40.0, idle=0.30)
    assert all(capacity.STATE_CPU not in s.states for s in busy.run(900))
    sim = Sim(load5=30.0, idle=0.05)
    snaps = sim.run(400)
    # The first pass is at +10 s; the 5-minute idle share exists once a reading is 300 s old.
    assert _first(snaps, capacity.STATE_CPU) == 30, [s.states for s in snaps]
    assert snaps[30].reason == "CPU is saturated: 5-minute load 30 on 18 cores, 5% idle.", snaps[30].reason
    low_load = Sim(load5=26.0, idle=0.05)
    assert all(capacity.STATE_CPU not in s.states for s in low_load.run(900))
    clearing = sim.run(300, idle=0.30)
    assert _first(clearing, capacity.STATE_CPU, present=False) == 12, [s.states for s in clearing]
    still = Sim(load5=30.0, idle=0.05)
    still.run(400)
    assert all(capacity.STATE_CPU in s.states for s in still.run(600, idle=0.20)), "20 % idle is not 25 %"


def test_state_precedence_shows_the_first_that_holds() -> None:
    """Critical, swapping, heat, cpu, few left: the one shown is the first that holds."""
    sim = Sim(n=1, thermal="trapping", pressure=procs.PRESSURE_CRITICAL)
    snap = sim.step()
    assert snap.states == (capacity.STATE_CRITICAL, capacity.STATE_HEAT, capacity.STATE_FEW_LEFT), snap.states
    assert snap.state == capacity.STATE_CRITICAL and snap.severity == "crit"


def test_an_hour_at_steady_pressure_stays_calm() -> None:
    """Trap 2.10 / E12: the evidence Mac sat at pressure warning with about 24 GB of flat swap
    and a load two to three times its cores all session. With room above the threshold and
    some idle left, an hour of that raises no state at all, so nothing can notify."""
    sim = Sim(n=6, pressure=procs.PRESSURE_WARNING, swap=24 * GIB, load5=40.0, idle=0.30)
    snaps = []
    for index in range(360):
        noise = (index % 7 - 3) * 40 * MIB  # tens of megabytes in and out
        snaps.append(sim.step(10, swap=24 * GIB + noise))
    assert all(s.states == () and s.state == capacity.STATE_CALM for s in snaps), sorted({s.states for s in snaps})
    assert snaps[-1].reason == "24.0 GB already in swap; room for 6 more sessions of about 500 MB.", snaps[-1].reason


# ---------------------------------------------------------------------------
# Runaways (SPEC 4.6)
# ---------------------------------------------------------------------------


def _vitest(seconds: float) -> int:
    """The colleague's curve: about 150 MB a second for about 30 s from 100 MB, then a plateau
    at 4.5 GB. Returns the footprint in bytes at ``seconds``."""
    return int(min(100 + 150 * seconds, 4.5 * 1024) * MIB)


def _vitest_sim(start: float, ppid: int = 1, path: str = NODE) -> tuple[Sim, dict[str, Any]]:
    row = _proc(ppid, 0, ("node", "/work/orbit/node_modules/.bin/vitest", f"--token={CANARY}"), path, cwd=f"/clients/{CANARY}")
    row["footprint"] = _vitest(start)
    sim = Sim({7000: row})
    return sim, row


def _vitest_run(sim: Sim, row: dict[str, Any], start: float, seconds: float, cpu: float) -> list[capacity.CapacitySnapshot]:
    snaps = []
    t = start
    for _ in range(int(seconds // 10) + 1):
        row["footprint"] = _vitest(t)
        row["cpu_ns"] = int(row.get("cpu_ns", 0) + (10e9 * cpu if t > start else 0))
        snaps.append(sim.step(10 if t > start else 0))
        t += 10
    return snaps


def test_the_vitest_curve_is_listed_because_it_stays_never_for_the_climb_alone() -> None:
    """SPEC 4.6, 4 December 2026: nearly every build climbs like the colleague's curve and then
    ends (58 notifications on the rule's first day, 46 of them for a process under a minute old),
    so the climb alone lists nothing. The colleague's worker stays, detached and at full CPU:
    *stuck* lists it after its two minutes (the hot streak starts at t = 20 s, at 3.1 GB), under
    that name, and it stays listed. The owner is ``detached`` (launchd parent)."""
    sim, row = _vitest_sim(0)
    snaps = _vitest_run(sim, row, 0, 400, 1.0)
    raised = [index for index, snap in enumerate(snaps) if snap.runaways]
    assert raised and raised[0] == 14, [(index, s.runaways) for index, s in enumerate(snaps[:16])]
    alarm = snaps[14].runaways[0]
    assert (alarm.pid, alarm.rule, alarm.owner, alarm.label) == (7000, "stuck", "detached", "node vitest"), alarm
    assert all(s.runaways and s.runaways[0].rule == "stuck" for s in snaps[14:]), "raised once, kept while alive"
    assert CANARY not in repr(snaps), "the argv or folder reached a runaway"
    # The same climb at 30 % CPU (a file being loaded, say) is not a runaway, however long it stays.
    calm, calm_row = _vitest_sim(0)
    assert not any(s.runaways for s in _vitest_run(calm, calm_row, 0, 400, 0.3))


def _under_a_shell() -> tuple[Sim, dict[str, Any]]:
    """The colleague's climb started from a terminal shell: not detached, so *stuck* cannot hold."""
    sim, row = _vitest_sim(0, ppid=6001)
    sim.rows[6001] = _proc(1, 10, ("-zsh",), "/bin/zsh", tdev=0x1000003)
    return sim, row


def test_a_build_that_climbs_and_ends_is_never_listed() -> None:
    """A typecheck or a test run climbs by gigabytes in half a minute at full CPU and ends. It is
    listed at no pass, while it runs or after, and nothing is kept for it."""
    build, row = _under_a_shell()
    snaps = _vitest_run(build, row, 0, 90, 1.0)
    assert build.engine._tracks, "the climb is being watched"  # noqa: SLF001
    del build.rows[7000]  # the build ends at t = 90 s
    snaps += [build.step(10) for _ in range(40)]
    assert not any(s.runaways for s in snaps), [index for index, s in enumerate(snaps) if s.runaways]
    assert not build.engine._tracks, "nothing is kept for a process that ended"  # noqa: SLF001
    # One that takes four and a half minutes is a build too.
    long_build, long_row = _under_a_shell()
    snaps = _vitest_run(long_build, long_row, 0, 270, 1.0)
    del long_build.rows[7000]
    snaps += [long_build.step(10) for _ in range(40)]
    assert not any(s.runaways for s in snaps)


def test_a_climb_that_stays_is_listed_as_fast_five_minutes_after_the_rule_fired() -> None:
    """The rule first fires at pass 3 (t = 30 s: 1.6, 3.1 and 4.5 GB in 20 s at full CPU). The
    process is listed 300 s after that and not 10 s sooner, and then for as long as it lives."""
    sim, row = _under_a_shell()
    snaps = _vitest_run(sim, row, 0, 400, 1.0)
    raised = [index for index, snap in enumerate(snaps) if snap.runaways]
    assert raised and raised[0] == 33, raised[:3]
    alarm = snaps[33].runaways[0]
    assert (alarm.pid, alarm.rule, alarm.label) == (7000, "fast", "node vitest"), alarm
    assert all(s.runaways and s.runaways[0].rule == "fast" for s in snaps[33:]), "kept while alive"


def test_a_listed_alarm_keeps_its_name() -> None:
    """Listed as *fast* after its five minutes, the same detached process later burns at full CPU
    for two minutes. Its row keeps its name: a renamed alarm is a new key and a second
    notification for nothing new."""
    sim, row = _vitest_sim(0)  # detached
    names = []
    for index in range(60):  # 10 s passes, t = 0 .. 590 s
        t = 10 * index
        row["footprint"] = _vitest(t)
        cpu = 1.0 if (t <= 30 or t >= 340) else 0.3  # the climb, a quiet five minutes, then burning
        row["cpu_ns"] = int(row.get("cpu_ns", 0) + (10e9 * cpu if index else 0))
        names.append(tuple(r.rule for r in sim.step(10 if index else 0).runaways))
    assert names[32] == () and names[33] == ("fast",), names[30:35]
    assert all(name == ("fast",) for name in names[33:]), names[44:50]


def test_the_vitest_curve_raises_stuck_on_the_plateau() -> None:
    """If the panel was not running during the climb, *stuck* sees the plateau: a launchd-parented
    dev tool at 4.5 GB and full CPU, after two minutes of it. An app at the same size and CPU,
    or the same node under a terminal shell, is not stuck."""
    sim, row = _vitest_sim(60)
    snaps = _vitest_run(sim, row, 60, 200, 1.0)
    raised = [index for index, snap in enumerate(snaps) if snap.runaways]
    # Pass 0 has no CPU rate; pass 1 (t = 70 s) starts the hot streak; 120 s later is pass 13.
    assert raised and raised[0] == 13, [len(s.runaways) for s in snaps]
    assert snaps[13].runaways[0].rule == "stuck" and snaps[13].runaways[0].owner == "detached"
    app, app_row = _vitest_sim(60, path="/Applications/Orbit Browser.app/Contents/MacOS/Orbit")
    app_row["argv"] = ("/Applications/Orbit Browser.app/Contents/MacOS/Orbit",)
    assert not any(s.runaways for s in _vitest_run(app, app_row, 60, 300, 1.0))
    shell, shell_row = _vitest_sim(60, ppid=6001)
    shell.rows[6001] = _proc(1, 10, ("-zsh",), "/bin/zsh", tdev=0x1000003)
    assert not any(s.runaways for s in _vitest_run(shell, shell_row, 60, 300, 1.0))
    small, small_row = _vitest_sim(60)
    small_row_cap = 1.9 * 1024 * MIB
    snaps = []
    for _ in range(30):
        small_row["footprint"] = int(small_row_cap)
        small_row["cpu_ns"] = int(small_row.get("cpu_ns", 0) + 10e9)
        snaps.append(small.step(10))
    assert not any(s.runaways for s in snaps), "1.9 GB is under the 2 GB of stuck"


def test_slow_growth_over_two_consecutive_hours() -> None:
    """Slow: 300 MB an hour or more for two consecutive hours on a process above 1 GB. 350 MB an
    hour raises after two hours (not after one); 250 MB an hour never does."""

    def drive(mb_per_hour: float, hours: float) -> list[capacity.CapacitySnapshot]:
        row = _proc(1, 1200, ("/work/bin/indexer",), "/work/bin/indexer")
        sim = Sim({7100: row})
        out = []
        for minute in range(int(hours * 60) + 1):
            row["footprint"] = int((1200 + mb_per_hour * minute / 60) * MIB)
            out.append(sim.step(60 if minute else 0))
        return out

    fast_enough = drive(350, 2.2)
    raised = [index for index, snap in enumerate(fast_enough) if snap.runaways]
    # Listed the pass it holds: slow carries its own two hours and waits no five minutes more.
    assert raised and raised[0] == 120, raised[:3]
    alarm = fast_enough[raised[0]].runaways[0]
    assert alarm.rule == "slow" and 5.0 <= alarm.growth_mb_min <= 7.0, alarm
    assert not any(s.runaways for s in drive(250, 2.5))
    assert not any(s.runaways for s in drive(350, 1.5)), "one hour of growth is not two"


def test_a_runaway_names_its_session_or_its_tool() -> None:
    """Each alarm names its owner: the session's name (the fleet's, when it lists one), or the tool's label."""
    rows = {
        100: _proc(50, 500, ("claude",), CLAUDE),
        101: _proc(100, 600, ("node", "/work/orbit/node_modules/.bin/vitest"), NODE),
        2000: _proc(1, 800, ("/Applications/Cursor.app/Contents/MacOS/Cursor",), "/Applications/Cursor.app/Contents/MacOS/Cursor"),
        2001: _proc(2000, 600, ("node", "/opt/cursor/server.js"), NODE),
    }
    sim = Sim(rows)
    sim.sessions = [SimpleNamespace(pid=100, name="orbit-7c", status="busy", cwd="/work/orbit")]
    t = 0
    snaps = []
    for index in range(33):  # a minute of climbing, then they stay
        if index < 6:
            for pid in (101, 2001):
                rows[pid]["footprint"] = int((600 + 700 * t / 10) * MIB)
                rows[pid]["cpu_ns"] = int(rows[pid].get("cpu_ns", 0) + 10e9)
        snaps.append(sim.step(10))
        t += 10
    # The rule fires at the third pass; both are listed 300 s later, each under its owner.
    assert not snaps[31].runaways, snaps[31].runaways
    owners = {r.pid: r.owner for r in snaps[32].runaways}
    assert owners == {101: "orbit-7c", 2001: "Cursor"}, snaps[32].runaways


def test_a_session_gains_a_growth_rate_once_there_are_enough_samples() -> None:
    """``SessionLoad.growth_mb_min`` is ``None`` until three samples span a minute, then MB a minute."""
    rows = {100: _proc(50, 500, ("claude",), CLAUDE)}
    sim = Sim(rows)
    rates = []
    for index in range(10):
        rows[100]["footprint"] = (500 + 20 * index) * MIB  # 20 MB per 10 s pass: 120 MB a minute
        rates.append(sim.step(10).sessions[0].growth_mb_min)
    assert rates[:6] == [None] * 6, rates
    assert rates[6] == 120.0 and rates[-1] == 120.0, rates


# ---------------------------------------------------------------------------
# The self check (SPEC 4.9) and bounded memory
# ---------------------------------------------------------------------------


def test_the_self_check_trips_after_three_passes_and_clears_after_one() -> None:
    """Above ``capacity_self_cap_mb`` (1,024) for three consecutive passes: ``self_over_cap``.
    One pass under clears it. Exactly at the cap is not above it."""
    rows = {700: _proc(1, 1000, ("python3",), "/opt/python/bin/python3")}
    sim = Sim(rows, self_pid=700)
    flags = []
    for footprint in (1100, 1100, 1024, 1100, 1100, 1100, 1100, 900, 1100):
        rows[700]["footprint"] = footprint * MIB
        flags.append(sim.step().self_over_cap)
    assert flags == [False, False, False, False, False, True, True, False, False], flags
    sim.settings["capacity_self_cap_mb"] = 2048
    rows[700]["footprint"] = 1500 * MIB
    assert [sim.step().self_over_cap for _ in range(4)] == [False] * 4


def _items(value: Any, seen: set[int] | None = None) -> int:
    """How many items the engine holds, counted through every container it reaches."""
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


def test_ten_thousand_exited_pids_leave_the_engine_small() -> None:
    """This panel had a leak (E2). Ten thousand short-lived large processes, twenty alive at a
    time, each seen for a few passes: everything the engine remembers is pruned when a process
    exits, so its state stays the size of what is alive now."""
    rows: dict[int, dict[str, Any]] = {100: _proc(50, 500, ("claude",), CLAUDE)}
    sim = Sim(rows)
    sim.step()
    baseline = _items({k: v for k, v in sim.engine.__dict__.items() if k not in ("_table", "_clock")})
    for batch in range(500):
        for pid in list(rows):
            if pid != 100:
                del rows[pid]
        for index in range(20):
            pid = 10_000 + batch * 20 + index
            if index % 4 == 0:  # a session root that comes and goes
                rows[pid] = _proc(50, 600, ("claude",), CLAUDE, cpu_ns=batch * 10**9)
            else:
                rows[pid] = _proc(100 if index % 2 else 1, 600 + index * 10, ("node", f"/work/w{index}.js"), NODE, cpu_ns=batch * 10**9)
        sim.step()
    for pid in list(rows):
        if pid != 100:
            del rows[pid]
    for _ in range(40):
        sim.step()
    after = _items({k: v for k, v in sim.engine.__dict__.items() if k not in ("_table", "_clock")})
    assert after <= baseline + 600, (baseline, after)


def test_a_failed_pass_keeps_the_figures_marked_stale_and_diagnostics_hold_no_argv() -> None:
    """SPEC 3.3: a failed pass says so (``ok=False``, a note) and keeps the previous figures
    marked stale; it does not draw zeros. The diagnostics ring is bounded and carries no argv."""
    rows = {100: _proc(50, 500, ("claude", f"--key={CANARY}"), CLAUDE, cwd=f"/clients/{CANARY}")}
    table = _table(rows)
    host = [_host()]
    table.host = lambda: host[0]  # type: ignore[method-assign]
    clock = [1000.0]
    monitor = capacity.CapacityMonitor(settings=lambda: dict(SETTINGS), table=table, clock=lambda: clock[0])
    first = monitor.refresh()
    assert first is not None and first.ok and first.headroom == 6
    host[0] = None  # type: ignore[assignment]
    clock[0] += 10
    failed = monitor.refresh()
    assert failed is not None and failed.ok is False and failed.stale is True, failed
    assert failed.headroom == 6 and failed.machine == first.machine and failed.notes, failed
    for _ in range(100):
        clock[0] += 10
        monitor.refresh(force=True)
    lines = monitor.diagnostics()
    assert 0 < len(lines) <= 40, len(lines)
    assert not any(CANARY in line for line in lines), lines


# ---------------------------------------------------------------------------
# Wave 7 fix round: X10 (the newest answered sample) and X11 (a subtree read whole or not at all)
# ---------------------------------------------------------------------------


def _kids_of_session(rows: dict[int, dict[str, Any]], table_class: Any = StaticTable) -> Any:
    table = table_class(rows, _host())
    for row in rows.values():
        row.setdefault("start_us", 5_000_000)
    for pid, row in table._procs.items():  # noqa: SLF001
        row.setdefault("start_us", 5_000_000 + pid)
    engine = capacity.CapacityEngine(table, clock=lambda: 1_000_100.0, self_pid=1, folder_stat=lambda _p: None)
    snap = engine.sample()
    return next(s for s in snap.sessions if s.pid == 100).kids


def test_x11_a_childs_footprint_is_known_only_when_its_whole_subtree_was_read() -> None:
    """X11: a session's child is drawn with the footprint of its whole subtree. The figure is
    known only when every member that still exists was read: a member of another user (whose
    memory this user cannot read) or one whose read was refused while it runs makes it None;
    a subtree larger than the walk's bound of 4,096 members is None, never the sum so far (the
    reviewer's 4,097 one-byte members read as 4,096 bytes); a member that ended between the
    list and its read is simply not counted."""
    server = ("node", "/srv/tools/server.mjs")

    def base() -> dict[int, dict[str, Any]]:
        return {100: _proc(50, 500, ("claude",), CLAUDE), 101: _proc(100, 10, server, NODE)}

    big = base()
    for n in range(4096):
        big[2000 + n] = _proc(101, 1 / MIB, ("node", "/srv/tools/w.mjs"), NODE)
    assert _kids_of_session(big)[0][1] is None, "4,097 members: past the bound, no figure"
    under = base()
    for n in range(4095):
        under[2000 + n] = _proc(101, 1 / MIB, ("node", "/srv/tools/w.mjs"), NODE)
    assert _kids_of_session(under)[0][1] == 10 * MIB + 4095, "the control: 4,096 members are read whole"

    foreign = base()
    foreign[102] = _proc(101, 5, ("node", "/srv/tools/x.mjs"), NODE, uid=0, ruid=0)
    assert _kids_of_session(foreign)[0][1] is None, "another user's member is not read: unknown, never left out"

    class _Ends(StaticTable):
        def usage(self, pid: int) -> Any:
            if pid == 103:
                self._procs.pop(103, None)  # it ends between the list and its read
            return super().usage(pid)

    ended = base()
    ended[103] = _proc(101, 5, ("node", "/srv/tools/y.mjs"), NODE)
    assert _kids_of_session(ended, _Ends)[0][1] == 10 * MIB, "an ended member is not counted"
    read = base()
    read[103] = _proc(101, 5, ("node", "/srv/tools/y.mjs"), NODE)
    assert _kids_of_session(read)[0][1] == 15 * MIB, "the control: a member read is counted"


def test_x10_latest_is_the_newest_answered_sample_whatever_its_display_key() -> None:
    """X10: refresh returns the previous object while nothing a person can see has changed, and
    the display key leaves out the developer-tool counts and each session's children. Tuning
    and the MCP cost read those, so they would read a pass minutes old: two typechecks that
    started read as none. latest() is the newest answered sample, published or not; a failed
    pass does not replace it; and refresh's own rule is unchanged."""
    rows = {100: _proc(50, 500, ("claude",), CLAUDE), 400: _proc(1, 4, ("-zsh",), "/bin/zsh")}
    table = _table(rows)
    host = [_host()]
    table.host = lambda: host[0]  # type: ignore[method-assign]
    clock = [1000.0]
    monitor = capacity.CapacityMonitor(settings=lambda: dict(SETTINGS), table=table, clock=lambda: clock[0])
    assert monitor.latest() is None, "nothing answered yet"
    first = monitor.refresh()
    assert first is not None and monitor.latest() is first
    assert first.dev_counts == () or all(label != "tsc" for label, _n, _f in first.dev_counts), first.dev_counts
    table._procs[501] = _proc(400, 30, ("tsc", "--noEmit"), "/opt/tools/bin/tsc", start_us=6_000_501)  # noqa: SLF001
    table._procs[502] = _proc(400, 30, ("tsc", "--noEmit"), "/opt/tools/bin/tsc", start_us=6_000_502)  # noqa: SLF001
    clock[0] += 10
    again = monitor.refresh()
    newest = monitor.latest()
    assert again is first, "refresh keeps its publish-on-change rule"
    assert newest is not None and newest is not first and newest.display_key() == first.display_key()
    assert [(label, n) for label, n, _f in newest.dev_counts if label == "tsc"] == [("tsc", 2)], newest.dev_counts
    host[0] = None  # type: ignore[assignment]
    clock[0] += 10
    failed = monitor.refresh()
    assert failed is not None and failed.ok is False
    assert monitor.latest() is newest, "a failed pass does not replace the newest answered sample"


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
