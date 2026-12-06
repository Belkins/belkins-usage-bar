"""`bswap capacity`, the doctor's Machine section and the TUI's Capacity submenu (SPEC-CAPACITY.md, phase 0).

What each test pins, and why it matters:

===  ===========================================================  ==============================================================
 1   the human output: headline, then every section, in order       :func:`test_the_human_output_has_the_headline_and_every_section`
 2   each subcommand prints its part; ``why`` adds up by hand         :func:`test_each_subcommand_prints_its_part_and_why_adds_up`
 3   the JSON schema, key by key, under all three aliases             :func:`test_the_json_schema_key_by_key`
 4   a secret in an argv, a folder or an environment never prints     :func:`test_a_canary_in_an_argv_a_folder_or_an_environment_never_prints`
 5   a pass that cannot read prints its note and no figure            :func:`test_a_pass_that_cannot_read_prints_the_note_and_no_figure`
 6   help, an unknown flag (exit 2), the typo hint, registration      :func:`test_help_unknown_flag_typo_hint_and_registration`
 7   the doctor's section 5 and exactly three kinds of issue          :func:`test_the_doctor_carries_the_machine_section_and_counts_three_issues`
 8   the doctor and the TUI count the same Machine issues             :func:`test_the_doctor_and_the_tui_count_the_same_machine_issues`
 9   the Capacity submenu rows come from the same view                :func:`test_the_capacity_submenu_is_built_from_the_doctor_view`
10   under the test flag no live process is read unless asked         :func:`test_under_no_reveal_capacity_reads_no_live_process`
===  ===========================================================  ==============================================================

No test here reads another live process or signals one. The process table is a
:class:`~cc_usage_widget.procs.StaticTable` with synthetic names, injected by
replacing ``capacity.default_table`` (and ``procs.default_table`` for the
panel's own footprint), or a hand-built snapshot injected by replacing
``capacity.collect_once``. Each test restores what it replaced.

Run with::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_capacity_cli.py
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import io
import json
import os
import re
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import bswap_cli, capacity, procs  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CANARY = "CAPACITY_CLI_CANARY_5K9_do_not_leak"
FIXED_NOW = 1_790_000_000.0
PANEL_PID = 4242
CLAUDE = "/opt/pat/claude/versions/9.9.9"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Skip(Exception):
    """Raised by a test whose optional dependency is missing: counted as a skip, never as a pass."""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _host(**over: Any) -> HostSample:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB,
        free=1 * GIB,
        purgeable=1 * GIB,
        inactive=12 * GIB,
        file_backed=5 * GIB,
        compressor_occupied=9 * GIB,
        compressor_stored=57 * GIB,
        swap_used=18 * GIB,
        swap_total=20 * GIB,
        pressure=procs.PRESSURE_NORMAL,
        load1=6.0,
        load5=7.0,
        load15=8.0,
        ncpu=18,
        cpu_idle_ticks=700,
        cpu_total_ticks=1000,
        thermal="nominal",
        disk_free=600 * GIB,
        disk_total=1800 * GIB,
    )
    base.update(over)
    return HostSample(**base)


def _proc(ppid: int, footprint_mb: int, argv: tuple[str, ...], path: str, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(
        ppid=ppid,
        uid=UID,
        ruid=UID,
        start_us=1_000_000 + ppid,
        footprint=footprint_mb * MIB,
        resident=footprint_mb * MIB // 2,
        argv=argv,
        path=path,
        cwd="/work/orbit",
    )
    row.update(over)
    return row


def _procs(panel_mb: int = 90) -> dict[int, dict[str, Any]]:
    """Two seats of 600 MB and 400 MB (one child each), one AI tool, one heavy app, the panel."""
    return {
        100: _proc(50, 500, ("claude",), CLAUDE, comm="9.9.9", cwd="/work/orbit"),
        101: _proc(100, 100, ("node", "/opt/mcp/server.js"), "/opt/node/bin/node"),
        200: _proc(50, 300, ("claude", "--resume"), CLAUDE, comm="9.9.9", cwd="/work/lumen"),
        201: _proc(200, 100, ("python3", "helper.py"), "/usr/bin/python3"),
        300: _proc(1, 2048, ("/Applications/Antigravity.app/Contents/MacOS/Antigravity",), "/Applications/Antigravity.app/Contents/MacOS/Antigravity"),
        400: _proc(1, 3072, ("/Applications/Orbit Browser.app/Contents/MacOS/Orbit",), "/Applications/Orbit Browser.app/Contents/MacOS/Orbit"),
        PANEL_PID: _proc(1, panel_mb, ("python3", "-m", "cc_usage_widget"), "/usr/bin/python3"),
    }


def _table(host: HostSample | None = None, **kw: Any) -> StaticTable:
    return StaticTable(_procs(**kw), host or _host())


FLEET_ROWS = (fleet_mod.SessionRow(pid=100, cwd="/work/orbit", name="orbit-7c", status="waiting"),)


def _snapshot(**over: Any) -> capacity.CapacitySnapshot:
    """A hand-built snapshot for the states and alarms the baseline engine does not raise yet."""
    machine = capacity.Machine(
        ram_total=48 * GIB,
        wanted=60 * GIB,
        available=7 * GIB,
        swap_used=18 * GIB,
        swap_total=20 * GIB,
        pressure="normal",
        cpu_busy_pct=30.0,
        load1=6.0,
        load5=7.0,
        ncpu=18,
        thermal="nominal",
        disk_free=600 * GIB,
        disk_total=1800 * GIB,
    )
    base: dict[str, Any] = dict(
        sampled_at=FIXED_NOW,
        ok=True,
        machine=machine,
        headroom=6,
        per_session=500 * MIB,
        state=capacity.STATE_CALM,
        states=(),
        reason="18.0 GB already in swap",
        self_footprint=90 * MIB,  # the panel's own, as the engine reports it for the pid in the lock
        sessions=(
            capacity.SessionLoad(pid=100, start_us=7, name="orbit-7c", status="busy", footprint=600 * MIB, procs=2),
        ),
        tools=(
            capacity.ToolGroup(
                key="antigravity",
                label="Antigravity",
                procs=1,
                footprint=2 * GIB,
                top=capacity.ProcLine(pid=300, start_us=9, label="Antigravity", footprint=2 * GIB),
            ),
        ),
        other_apps=(capacity.ToolGroup(key="app:Orbit Browser", label="Orbit Browser", kind=capacity.KIND_APP, procs=1, footprint=3 * GIB),),
        top_cpu=(capacity.ProcLine(pid=501, start_us=11, label="node vitest", footprint=4 * GIB, cpu_pct=97.0, owner="orbit-7c"),),
        runaways=(),
    )
    base.update(over)
    return capacity.CapacitySnapshot(**base)


RUNAWAY = capacity.Runaway(
    pid=501,
    start_us=11,
    label="node vitest",
    owner="orbit-7c",
    rule=capacity.RULE_FAST,
    footprint=4608 * MIB,
    growth_mb_min=9000.0,
    cpu_pct=97.0,
)


@contextlib.contextmanager
def _env(overrides: dict[str, str | None]) -> Iterator[None]:
    saved = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def _isolated(
    *,
    table: Any = None,
    snapshot: capacity.CapacitySnapshot | None = None,
    panel_running: bool = True,
    settings: dict[str, Any] | None = None,
    fleet_rows: tuple[Any, ...] = FLEET_ROWS,
    live_flag: str | None = "1",
) -> Iterator[SimpleNamespace]:
    """Redirect every path the CLI and the doctor read into a temporary folder, and inject the table.

    ``table`` replaces ``capacity.default_table`` and ``procs.default_table``; ``snapshot``
    replaces ``capacity.collect_once``. With ``panel_running`` a real ``widget.lock`` holding
    :data:`PANEL_PID` is flock-held for the duration, so the panel is found by the same
    ``_probe_lock_pid`` the wake protocol uses.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget = root / "widget"
        for sub in ("widget", "backup", "LaunchAgents", "local_bin", "sessions"):
            (root / sub).mkdir()
        if settings is not None:
            (widget / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        saved = {
            "WIDGET_DIR": bswap_cli.WIDGET_DIR,
            "_backup_dir": bswap_cli._backup_dir,
            "_claude_config_path": bswap_cli._claude_config_path,
            "_codex_auth_path": bswap_cli._codex_auth_path,
            "_launch_agents_dir": bswap_cli._launch_agents_dir,
            "_local_bin_dir": bswap_cli._local_bin_dir,
            "_installed_claude_swap_version": bswap_cli._installed_claude_swap_version,
            "_now_ts": bswap_cli._now_ts,
            "_sleep": bswap_cli._sleep,
            "_CAPACITY_CPU_WINDOW_S": bswap_cli._CAPACITY_CPU_WINDOW_S,
            "_run_cswap": bswap_cli._run_cswap,
            "create_account_source": accounts_mod.create_account_source,
            "fleet_collect": fleet_mod.collect,
            "cap_default_table": capacity.default_table,
            "cap_collect_once": capacity.collect_once,
            "procs_default_table": procs.default_table,
        }
        cswap_calls: list[list[str]] = []
        lock_fd: int | None = None
        try:
            bswap_cli.WIDGET_DIR = widget
            bswap_cli._backup_dir = lambda: root / "backup"  # type: ignore[assignment]
            bswap_cli._claude_config_path = lambda _s=None: root / ".claude.json"  # type: ignore[assignment]
            bswap_cli._codex_auth_path = lambda: root / ".codex" / "auth.json"  # type: ignore[assignment]
            bswap_cli._launch_agents_dir = lambda: root / "LaunchAgents"  # type: ignore[assignment]
            bswap_cli._local_bin_dir = lambda: root / "local_bin"  # type: ignore[assignment]
            bswap_cli._installed_claude_swap_version = lambda: "1.3.0"  # type: ignore[assignment]
            bswap_cli._now_ts = lambda: FIXED_NOW  # type: ignore[assignment]
            bswap_cli._sleep = lambda _s: None  # type: ignore[assignment]
            bswap_cli._CAPACITY_CPU_WINDOW_S = 0.0
            bswap_cli._run_cswap = lambda args, **_kw: (cswap_calls.append(list(args)), 1)[1]  # type: ignore[assignment]
            accounts_mod.create_account_source = lambda *_a, **_kw: SimpleNamespace(  # type: ignore[assignment]
                refresh=lambda **_k: None,
                rows=lambda: (),
                active=lambda: None,
                sentinels=lambda: {},
                recent_events=lambda: (),
                autoswitch_threshold=lambda: 88.0,
                autoswitch_weekly_threshold=lambda: 88.0,
                autoswitch_model=lambda: "all",
                autoswitch_strategy=lambda: "best",
                autoswitch_enabled=lambda: True,
                last_error=None,
            )
            fleet_mod.collect = lambda **_kw: fleet_mod.FleetSnapshot(sessions=tuple(fleet_rows))  # type: ignore[assignment]
            if table is not None:
                capacity.default_table = lambda: table  # type: ignore[assignment]
                procs.default_table = lambda: table  # type: ignore[assignment]
            if snapshot is not None:
                capacity.collect_once = lambda *_a, **_kw: snapshot  # type: ignore[assignment]
            if panel_running:
                lock_path = widget / "widget.lock"
                lock_path.write_text(f"{PANEL_PID}\n", encoding="utf-8")
                lock_fd = os.open(str(lock_path), os.O_RDWR)
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _env(
                {
                    "CC_USAGE_WIDGET_NO_REVEAL": "1",
                    bswap_cli._CAPACITY_TEST_ENV: live_flag,
                    "CC_USAGE_WIDGET_SESSIONS_DIR": str(root / "sessions"),
                    "CC_USAGE_WIDGET_UPDATE_CHECK": None,
                    "BELKINS_MOCK_UPDATE_VERSION": None,
                    "BELKINS_TEST_LAUNCHCTL": "1",
                }
            ):
                yield SimpleNamespace(root=root, widget=widget, cswap_calls=cswap_calls)
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            bswap_cli.WIDGET_DIR = saved["WIDGET_DIR"]
            bswap_cli._backup_dir = saved["_backup_dir"]
            bswap_cli._claude_config_path = saved["_claude_config_path"]
            bswap_cli._codex_auth_path = saved["_codex_auth_path"]
            bswap_cli._launch_agents_dir = saved["_launch_agents_dir"]
            bswap_cli._local_bin_dir = saved["_local_bin_dir"]
            bswap_cli._installed_claude_swap_version = saved["_installed_claude_swap_version"]
            bswap_cli._now_ts = saved["_now_ts"]
            bswap_cli._sleep = saved["_sleep"]
            bswap_cli._CAPACITY_CPU_WINDOW_S = saved["_CAPACITY_CPU_WINDOW_S"]
            bswap_cli._run_cswap = saved["_run_cswap"]
            accounts_mod.create_account_source = saved["create_account_source"]
            fleet_mod.collect = saved["fleet_collect"]
            capacity.default_table = saved["cap_default_table"]
            capacity.collect_once = saved["cap_collect_once"]
            procs.default_table = saved["procs_default_table"]


def _run(argv: list[str]) -> tuple[int, str, str]:
    """Run one command through the real dispatch chain; returns ``(rc, stdout, stderr)`` with ANSI kept."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc, _notice = bswap_cli._dispatch_command(argv)
    return rc, out.getvalue(), err.getvalue()


def _plain(text: str) -> str:
    return ANSI.sub("", text)


def _arith_line(text: str, label: str) -> str:
    """The value column of one ``why`` line, by its label."""
    for line in _plain(text).splitlines():
        stripped = line.strip()
        if stripped.startswith(label):
            return stripped[len(label):].strip()
    raise AssertionError(f"no line {label!r} in:\n{_plain(text)}")


# ---------------------------------------------------------------------------
# 1-3. The command
# ---------------------------------------------------------------------------


def test_the_human_output_has_the_headline_and_every_section() -> None:
    """The first line a person reads is the token, the state word and the reason; then the machine,
    the sessions by footprint, the AI tools, the other heavy apps, the busiest processes and the
    runaways, in that order. Here: 1 + 1 + 5 = 7 GB can be handed out, 4 GB is kept in reserve,
    the median seat is 500 MB (600 and 400), so six more fit."""
    with _isolated(table=_table()):
        rc, out, err = _run(["capacity"])
    text = _plain(out)
    assert rc == 0, (rc, err)
    assert "+6 · calm · 18.0 GB already in swap" in text, text
    assert "7.0 GB can be handed out now" in text, text
    assert "48.0 GB RAM" in text and "18.0 GB of 20.0 GB in use" in text, text
    order = ["Machine", "Sessions by footprint (2)", "AI tools", "Other heavy apps", "Busiest processes", "Runaways"]
    # A single sample cannot see growth: the section says so. "None." would be a claim it cannot back.
    tail = _plain(out)[_plain(out).index("Runaways"):]
    assert "Not measured here: growth needs minutes of history." in tail and "None." not in tail, tail
    positions = [text.find(word) for word in order]
    assert all(p >= 0 for p in positions) and positions == sorted(positions), list(zip(order, positions))
    # The fleet's own name and status, by footprint: orbit-7c (600 MB) above lumen (400 MB).
    assert re.search(r"orbit-7c\s+600 MB\s+2 procs\s+0% CPU\s+waiting", text), text
    assert text.find("orbit-7c") < text.find("lumen"), text
    assert "└ node server.js 100 MB" in text, text
    assert re.search(r"Antigravity\s+2\.0 GB", text) and re.search(r"Orbit Browser\s+3\.0 GB", text), text
    assert err == "", err


def test_each_subcommand_prints_its_part_and_why_adds_up() -> None:
    """`sessions` and `tools` print their part alone. `why` prints the headroom figure line by line
    so a person can redo it: 1.0 + 1.0 + 5.0 = 7.0 GB available, minus 4.0 GB reserve = 3.0 GB of
    room, divided by the 500 MB median of two seats = 6. The reserve comes from the stored settings:
    with `capacity_reserve_gb` 2 the room is 5.0 GB and ten fit."""
    with _isolated(table=_table()):
        _rc, sessions_out, _e = _run(["capacity", "sessions"])
        _rc, tools_out, _e = _run(["capacity", "tools"])
        rc, why_out, err = _run(["capacity", "why"])
    sessions_text, tools_text = _plain(sessions_out), _plain(tools_out)
    assert "Sessions by footprint (2)" in sessions_text and "orbit-7c" in sessions_text, sessions_text
    assert "AI tools" not in sessions_text and "Memory wanted" not in sessions_text, sessions_text
    assert "AI tools" in tools_text and "Orbit Browser" in tools_text, tools_text
    assert "Sessions by footprint" not in tools_text and "Memory wanted" not in tools_text, tools_text
    assert rc == 0 and err == "", (rc, err)
    assert _arith_line(why_out, "free (incl. speculative)") == "1.0 GB", why_out
    assert _arith_line(why_out, "+ purgeable") == "1.0 GB"
    assert _arith_line(why_out, "+ file-backed") == "5.0 GB"
    assert _arith_line(why_out, "= available") == "7.0 GB"
    assert _arith_line(why_out, "- reserve").startswith("4.0 GB"), why_out
    assert "capacity_reserve_gb = 4" in why_out
    assert _arith_line(why_out, "= room") == "3.0 GB"
    assert _arith_line(why_out, "/ per session") == "500 MB   median of 2 interactive sessions", why_out
    assert _arith_line(why_out, "= headroom").startswith("6 "), why_out
    assert "these lines give" not in why_out, "the arithmetic disagreed with the engine on a plain fixture"
    assert "Sessions by footprint" not in _plain(why_out)

    with _isolated(table=_table(), settings={"capacity_reserve_gb": 2}):
        _rc, why2, _e = _run(["capacity", "why"])
    assert _arith_line(why2, "= room") == "5.0 GB", why2
    assert _arith_line(why2, "= headroom").startswith("10 "), why2

    # No seat to measure: the 550 MB default is named as the default, never as a median.
    lone = StaticTable({300: _proc(1, 2048, ("/Applications/Antigravity.app/Contents/MacOS/Antigravity",), "/Applications/Antigravity.app/Contents/MacOS/Antigravity")}, _host())
    with _isolated(table=lone, fleet_rows=(), panel_running=False):
        _rc, why3, _e = _run(["capacity", "why"])
    assert _arith_line(why3, "/ per session") == "550 MB   the default: no interactive session to measure", why3


EXPECTED_TOP_KEYS = [
    "ok",
    "stale",
    "sampled_at",
    "token",
    "machine",
    "headroom",
    "headroom_now",
    "per_session_bytes",
    "state",
    "states",
    "reason",
    "sessions",
    "tools",
    "other_apps",
    "top_cpu",
    "runaways",
    "leftovers",
    "self_footprint_bytes",
    "arithmetic",
    "notes",
    # SPEC-CAPACITY 13.7: one key added at the end, the control room; no existing key changes.
    "control",
    # SPEC-CAPACITY 17.1 and 17.2: the needs-you answer and the other tools, right after control.
    "needs",
    "vendors",
    # SPEC-CAPACITY 19.7: what each session's MCP servers hold, right after vendors (the contract).
    "mcp",
    # SPEC-CAPACITY 15.7: root's and other users' processes of 1 GB or more, added at the end.
    "system_big",
]
EXPECTED_MACHINE_KEYS = [
    "ram_total_bytes",
    "wanted_bytes",
    "available_bytes",
    "swap_used_bytes",
    "swap_total_bytes",
    "swap_growth_10min_bytes",
    "compressor_occupied_bytes",
    "compressor_stored_bytes",
    "pressure",
    "cpu_busy_pct",
    "load1",
    "load5",
    "ncpu",
    "thermal",
    "disk_free_bytes",
    "disk_total_bytes",
    # SPEC-CAPACITY 15.7: the compressor's segments, its limit and the share, added at the end.
    "wall_used",
    "wall_limit",
    "wall_share",
    # SPEC-CAPACITY 19.5 as joined: the 15-minute load and the Mac's kinds of core under its own
    # names, added at the end (cores_performance and cores_efficiency are gone: the build Mac
    # calls its kinds Super and Performance).
    "load15",
    "core_kinds",
]
EXPECTED_PROC_KEYS = ["pid", "start_us", "label", "footprint_bytes", "cpu_pct", "owner"]
EXPECTED_SESSION_KEYS = [
    "pid",
    "start_us",
    "name",
    "status",
    "headless",
    "footprint_bytes",
    "resident_bytes",
    "cpu_pct",
    "procs",
    "children",
    "growth_mb_min",
]
EXPECTED_TOOL_KEYS = ["key", "label", "kind", "procs", "footprint_bytes", "resident_bytes", "cpu_pct", "top"]
EXPECTED_RUNAWAY_KEYS = ["pid", "start_us", "label", "owner", "rule", "footprint_bytes", "growth_mb_min", "cpu_pct"]
EXPECTED_ARITH_KEYS = [
    "free_bytes",
    "purgeable_bytes",
    "file_backed_bytes",
    "available_bytes",
    "reserve_gb",
    "reserve_bytes",
    "room_bytes",
    "per_session_bytes",
    "sessions_measured",
    "per_session_is_default",
    "headroom",
    "headroom_now",
    "recomputed_headroom",
]


def test_the_command_names_the_panel_to_the_engine_and_never_itself() -> None:
    """Found in review: with nothing said, the engine takes the process it runs in for the panel.
    In the CLI that pulled `bswap` out of the session it was started from and printed its own
    40 MB as the panel's footprint. So the command names the pid that holds `widget.lock`, or 0
    when none does; and the panel's footprint it prints is that same snapshot's figure, the one
    the panel's own self check compares with its cap. The doctor and the TUI's counter take one
    quick pass (no half-second wait on every keypress); `bswap capacity` takes two, for CPU shares."""
    seen: list[dict[str, Any]] = []
    real = capacity.collect_once

    def recording(*args: Any, **kwargs: Any) -> Any:
        seen.append(dict(kwargs))
        return real(*args, **kwargs)

    with _isolated(table=_table(panel_mb=700)):
        capacity.collect_once = recording  # type: ignore[assignment]
        rc, out, _err = _run(["capacity", "--json"])
        doc = json.loads(out)
        _rc, doctor_out, _e = _run(["doctor", "--json"])
        machine = json.loads(doctor_out)["machine"]
        bswap_cli._capacity_machine_view(quick=True)
    assert rc == 0 and [k["self_pid"] for k in seen] == [PANEL_PID, PANEL_PID, PANEL_PID], seen
    assert [k["passes"] for k in seen] == [2, 1, 1], [k.get("passes") for k in seen]
    assert doc["self_footprint_bytes"] == 700 * MIB, doc["self_footprint_bytes"]
    assert machine["panel"] == {"running": True, "pid": PANEL_PID, "footprint_bytes": 700 * MIB, "self_cap_mb": 1024, "over_cap": False,
                                "self_budget_mb": 150, "over_budget": True}
    # The two seats keep their children: this process was not pulled out of anything.
    assert [s["procs"] for s in doc["sessions"]] == [2, 2], doc["sessions"]

    # One look at the lock per view (found in the second review): two looks can straddle a
    # self-restart, and the old process's size would be printed beside the new pid.
    looks: list[int] = []
    real_probe = bswap_cli._probe_lock_pid

    def counting(*args: Any, **kwargs: Any) -> Any:
        looks.append(1)
        return real_probe(*args, **kwargs)

    with _isolated(table=_table(panel_mb=700)):
        bswap_cli._probe_lock_pid = counting  # type: ignore[assignment]
        try:
            view = bswap_cli._capacity_machine_view(quick=True)
        finally:
            bswap_cli._probe_lock_pid = real_probe  # type: ignore[assignment]
    assert looks == [1], f"the doctor's view looked at the lock {len(looks)} times"
    assert view["panel"] == {"running": True, "pid": PANEL_PID, "footprint": 700 * MIB}, view["panel"]

    seen.clear()
    with _isolated(table=_table(), panel_running=False):
        capacity.collect_once = recording  # type: ignore[assignment]
        _rc, out, _err = _run(["capacity", "--json"])
        gone = json.loads(out)
    assert [k["self_pid"] for k in seen] == [0], seen
    assert gone["self_footprint_bytes"] is None, "no panel runs, and a size was printed for it"


def test_the_json_schema_key_by_key() -> None:
    """A SwiftBar plugin or a script reads `--json`: its keys, their order and their units are a
    contract. Sizes are bytes, a process is a label, and the output carries no ANSI."""
    with _isolated(table=_table()):
        outs = {alias: _run([alias, "--json"]) for alias in ("capacity", "cap", "machine")}
    for alias, (rc, out, err) in outs.items():
        assert rc == 0 and err == "" and "\x1b[" not in out, (alias, rc, err)
        doc = json.loads(out)
        assert list(doc) == EXPECTED_TOP_KEYS, (alias, list(doc))
    doc = json.loads(outs["capacity"][1])
    assert doc["ok"] is True and doc["token"] == "+6" and doc["headroom"] == 6
    assert doc["per_session_bytes"] == 500 * MIB, doc["per_session_bytes"]
    # The sentence is the engine's, and its wording is pinned by the engine's own tests. The CLI's
    # part is to carry it unchanged: the same fixture through the engine gives the expected words.
    engine_reason = capacity.collect_once(FLEET_ROWS, None, table=_table(), cpu_window=0.0).reason
    assert engine_reason.startswith("18.0 GB already in swap"), engine_reason
    assert doc["state"] == "calm" and doc["states"] == [] and doc["reason"] == engine_reason, doc["reason"]
    assert list(doc["machine"]) == EXPECTED_MACHINE_KEYS, list(doc["machine"])
    assert doc["machine"]["available_bytes"] == 7 * GIB and doc["machine"]["ram_total_bytes"] == 48 * GIB
    assert [list(s) for s in doc["sessions"]] == [EXPECTED_SESSION_KEYS] * 2
    first = doc["sessions"][0]
    assert (first["name"], first["status"], first["footprint_bytes"], first["procs"]) == ("orbit-7c", "waiting", 600 * MIB, 2), first
    assert [list(c) for c in first["children"]] == [EXPECTED_PROC_KEYS] and first["children"][0]["label"] == "node server.js"
    assert [list(t) for t in doc["tools"]] == [EXPECTED_TOOL_KEYS]
    assert (doc["tools"][0]["key"], doc["tools"][0]["footprint_bytes"]) == ("antigravity", 2048 * MIB)
    assert list(doc["tools"][0]["top"]) == EXPECTED_PROC_KEYS
    assert [(t["label"], t["footprint_bytes"]) for t in doc["other_apps"]] == [("Orbit Browser", 3072 * MIB)]
    # A single sample cannot measure growth: null and a note, never an empty list that reads as "none".
    assert doc["runaways"] is None and isinstance(doc["top_cpu"], list), doc["runaways"]
    # The panel's own footprint (the pid in the lock: 90 MB in the fixture), not this process's.
    assert doc["self_footprint_bytes"] == 90 * MIB, doc["self_footprint_bytes"]
    assert list(doc["arithmetic"]) == EXPECTED_ARITH_KEYS, list(doc["arithmetic"])
    arith = doc["arithmetic"]
    assert arith["free_bytes"] + arith["purgeable_bytes"] + arith["file_backed_bytes"] == arith["available_bytes"] == 7 * GIB
    assert (arith["reserve_bytes"], arith["room_bytes"], arith["recomputed_headroom"]) == (4 * GIB, 3 * GIB, 6)
    assert doc["notes"] == [bswap_cli._CAPACITY_RUNAWAY_NOTE] and "single sample" in doc["notes"][0], doc["notes"]

    # A runaway is in a snapshot only when its engine has history; a hand-built one stands in for that.
    with _isolated(snapshot=_snapshot(runaways=(RUNAWAY,))):
        rc, out, _err = _run(["capacity", "--json"])
    doc = json.loads(out)
    assert [list(r) for r in doc["runaways"]] == [EXPECTED_RUNAWAY_KEYS], doc["runaways"]
    assert (doc["runaways"][0]["label"], doc["runaways"][0]["rule"], doc["runaways"][0]["footprint_bytes"]) == ("node vitest", "fast", 4608 * MIB)
    assert [list(p) for p in doc["top_cpu"]] == [EXPECTED_PROC_KEYS] and doc["top_cpu"][0]["cpu_pct"] == 97.0
    assert doc["arithmetic"]["free_bytes"] is None, "parts that were not recorded must be null, not invented"


# ---------------------------------------------------------------------------
# 4-5. Privacy and honesty
# ---------------------------------------------------------------------------


def test_a_canary_in_an_argv_a_folder_or_an_environment_never_prints() -> None:
    """SPEC trap 2.9: an argv can hold a token, a folder names a client, an environment holds keys.
    The canary is planted in all three (and in a fleet row's folder) and reaches neither stdout nor
    stderr of any capacity view or of the doctor. The control: the session folder's OWN name
    (`placemark-9z`) does print, so the scan reads the stream where a leak would land."""
    table = StaticTable(
        {
            100: _proc(50, 500, ("claude", "--api-key", CANARY), CLAUDE, cwd=f"/clients/{CANARY}/placemark-9z", env={"TOKEN": CANARY}),
            101: _proc(100, 100, ("node", "/srv/app/server.js", f"--token={CANARY}", CANARY), "/opt/node/bin/node", cwd=f"/clients/{CANARY}/placemark-9z", env={"KEY": CANARY}),
            PANEL_PID: _proc(1, 90, ("python3", "-m", "cc_usage_widget", CANARY), "/usr/bin/python3", env={"SECRET": CANARY}),
        },
        _host(),
    )
    rows = (fleet_mod.SessionRow(pid=999, cwd=f"/clients/{CANARY}/elsewhere", name="", status="busy"),)
    with _isolated(table=table, fleet_rows=rows):
        runs = [_run(argv) for argv in (
            ["capacity"],
            ["capacity", "--json"],
            ["capacity", "sessions"],
            ["capacity", "tools"],
            ["capacity", "why", "--json"],
            ["doctor"],
            ["doctor", "--json"],
        )]
    for rc, out, err in runs:
        assert CANARY not in out and CANARY not in err, "a secret from an argv, a folder or an environment was printed"
    assert "placemark-9z" in _plain(runs[0][1]), "control: the folder's own name must print, or the scan proves nothing"

    # A failing pass names the exception's TYPE only: its message can carry a path.
    class _Exploding(StaticTable):
        def host(self) -> HostSample | None:
            raise RuntimeError(f"cannot read /clients/{CANARY}/orbit")

    with _isolated(table=_Exploding(dict(table._procs), _host())):
        rc, out, err = _run(["capacity", "--json"])
    doc = json.loads(out)
    assert rc == 0 and doc["ok"] is False, doc
    assert CANARY not in out and CANARY not in err, doc["notes"]
    assert doc["notes"] == ["the sample failed (RuntimeError)"], doc["notes"]


def test_a_pass_that_cannot_read_prints_the_note_and_no_figure() -> None:
    """The honesty rule (SPEC 3.3): with no process table the pass is `ok: false`, the note says
    why, the exit code is still 0, and no figure is printed: not the 550 MB default, not `calm`,
    not `+0`, not a zero machine."""
    with _isolated(table=None, panel_running=False):
        capacity.default_table = lambda: None  # type: ignore[assignment]
        procs.default_table = lambda: None  # type: ignore[assignment]
        rc, out, err = _run(["capacity"])
        rc_why, why_out, _e = _run(["capacity", "why"])
        rc_json, json_out, _e = _run(["capacity", "--json"])
        _rc, doctor_out, _e = _run(["doctor", "--json"])
    text = _plain(out)
    assert rc == 0 and rc_why == 0 and rc_json == 0, (rc, rc_why, rc_json, err)
    assert "Not measured." in text and "process readings are not available on this system" in text, text
    for invented in ("GB", "MB", "+0", "calm", "Sessions by footprint", "No live Claude Code session"):
        assert invented not in text, (invented, text)
    assert "= headroom" not in _plain(why_out) and "MB" not in _plain(why_out), why_out
    doc = json.loads(json_out)
    assert list(doc) == EXPECTED_TOP_KEYS
    assert doc["ok"] is False and doc["token"] == ""
    for key in ("machine", "headroom", "headroom_now", "per_session_bytes", "state", "self_footprint_bytes", "arithmetic", "runaways", "leftovers", "system_big"):
        assert doc[key] is None, (key, doc[key])
    for key in ("states", "sessions", "tools", "other_apps", "top_cpu"):
        assert doc[key] == [], (key, doc[key])
    assert doc["notes"] == ["process readings are not available on this system"], doc["notes"]
    machine = json.loads(doctor_out)["machine"]
    assert machine["ok"] is False and machine["headroom"] is None and machine["wanted_bytes"] is None, machine
    assert machine["headline"] == "not measured" and machine["issues"] == [], machine


# ---------------------------------------------------------------------------
# 6. Registration
# ---------------------------------------------------------------------------


def test_help_unknown_flag_typo_hint_and_registration() -> None:
    """`bswap capacity` behaves like every other command: `--help` documents the JSON keys, an
    unknown option goes to stderr with exit 2, a typo gets the did-you-mean hint (and is never
    passed through to the upstream binary), and the command is in the completions and the grouped
    help. `bswap sessions` still runs the Preserved-Thinking diagnostic."""
    with _isolated(table=_table()) as env:
        rc, out, err = _run(["capacity", "--help"])
        assert rc == 0 and "Usage:" in out and "bswap capacity [sessions|tools|why] [--json]" in _plain(out), out
        for key in EXPECTED_TOP_KEYS:
            assert key in out, key
        rc, out, err = _run(["capacity", "--bogus"])
        assert rc == 2 and "Unknown option for `bswap capacity`" in err and out == "", (rc, out, err)
        rc, out, err = _run(["capacity", "sessions", "why"])
        assert rc == 2 and "Unknown option" in err, (rc, err)
        rc, out, err = _run(["capcity"])
        assert rc == 2 and "Did you mean `bswap capacity`" in err, (rc, err)
        assert env.cswap_calls == [], env.cswap_calls
        hits: list[list[str]] = []
        saved = bswap_cli._cmd_sessions
        try:
            bswap_cli._cmd_sessions = lambda args: (hits.append(list(args)), 0)[1]  # type: ignore[assignment]
            assert _run(["sessions"])[0] == 0
        finally:
            bswap_cli._cmd_sessions = saved
        assert hits == [[]], hits
        help_out = io.StringIO()
        with contextlib.redirect_stdout(help_out):
            bswap_cli._cmd_help()
    assert "bswap capacity [sessions|tools|why] [--json]" in _plain(help_out.getvalue())
    for shell in ("zsh", "bash", "fish"):
        script = bswap_cli._render_completions(shell)
        assert re.search(r"capacity\b.*\bwhy\b", script), shell
    for alias in ("capacity", "cap", "machine"):
        assert alias in bswap_cli._ALL_KNOWN_COMMANDS, alias


# ---------------------------------------------------------------------------
# 7-10. The doctor, the TUI and the test gate
# ---------------------------------------------------------------------------


def _doctor_json(**iso: Any) -> dict[str, Any]:
    with _isolated(**iso):
        rc, out, err = _run(["doctor", "--json"])
    assert rc == 0, (rc, err)
    return json.loads(out)


def test_the_doctor_carries_the_machine_section_and_counts_three_issues() -> None:
    """Section 5 and the `machine` key come from one pass. Exactly three kinds of finding become
    doctor issues: the critical state, a runaway, and a panel above `capacity_self_cap_mb`
    (1,024 MB by default, binary). The soft states are a busy Mac's normal weather (SPEC 2.10) and
    raise none, an unread pass raises none, and `capacity_enabled: false` switches it all off."""
    calm = _doctor_json(snapshot=_snapshot(), table=_table(panel_mb=90))
    assert calm["machine"]["issues"] == [], calm["machine"]
    with _isolated(snapshot=_snapshot(), table=_table(panel_mb=90)):
        _rc, calm_text, _e = _run(["doctor"])
    all_clear = _plain(calm_text)[_plain(calm_text).index("5. Machine (Capacity)"):]
    # The all-clear names only what one sample can know: it must not vouch for "no runaway".
    assert "✓ No critical pressure, panel within its cap" in all_clear, all_clear
    assert "no runaway" not in all_clear.lower() and "watched by the running panel" in all_clear, all_clear
    assert calm["machine"]["panel"] == {"running": True, "pid": PANEL_PID, "footprint_bytes": 90 * MIB, "self_cap_mb": 1024, "over_cap": False,
                                        "self_budget_mb": 150, "over_budget": False}
    assert calm["machine"]["largest"] == {"label": "Orbit Browser", "kind": "app", "footprint_bytes": 3 * GIB}
    baseline = calm["issues_count"]

    bad_iso = dict(
        snapshot=_snapshot(state=capacity.STATE_CRITICAL, states=(capacity.STATE_CRITICAL,), runaways=(RUNAWAY,),
                           self_footprint=1100 * MIB),
        table=_table(panel_mb=1100),
    )
    bad = _doctor_json(**bad_iso)
    machine_issues = bad["machine"]["issues"]
    assert len(machine_issues) == 3, machine_issues
    assert any("memory pressure is critical" in i for i in machine_issues), machine_issues
    assert any("runaway node vitest (orbit-7c)" in i and "4.5 GB" in i for i in machine_issues), machine_issues
    assert any("1.1 GB" in i and "capacity_self_cap_mb (1024 MB)" in i for i in machine_issues), machine_issues
    assert bad["issues_count"] == baseline + 3 and all(i in bad["issues"] for i in machine_issues), bad["issues"]
    assert bad["machine"]["token"] == "mem!" and bad["machine"]["panel"]["over_cap"] is True

    with _isolated(**bad_iso):
        rc, out, _err = _run(["doctor"])
    text = _plain(out)
    assert rc == 0 and "5. Machine (Capacity)" in text, text
    section = text[text.index("5. Machine (Capacity)"):]
    assert "mem! · memory critical" in section, section
    assert "Memory wanted 60.0 GB of 48.0 GB RAM" in section and "Largest holder: Orbit Browser (app) 3.0 GB" in section, section
    assert f"Panel footprint: PID {PANEL_PID} · 1.1 GB (cap 1024 MB)" in section, section
    assert section.count("⚠ Machine:") == 3, section
    assert f"Doctor found {baseline + 3} item(s)" in text, text

    # The cap is binary and read from the settings: 1,020 MB stays under 1,024, 1,030 MB is over,
    # and with the cap raised to 2,048 a 1,100 MB panel is fine.
    def panel_issue(panel_mb: int, settings: dict[str, Any] | None = None) -> bool:
        doc = _doctor_json(snapshot=_snapshot(self_footprint=panel_mb * MIB), table=_table(panel_mb=panel_mb), settings=settings)
        return any("capacity_self_cap_mb" in i for i in doc["machine"]["issues"])

    assert panel_issue(1020) is False
    assert panel_issue(1030) is True
    assert panel_issue(1100, {"capacity_self_cap_mb": 2048}) is False

    # Soft states raise nothing; an unread pass raises nothing even if it says critical.
    soft = _doctor_json(snapshot=_snapshot(state=capacity.STATE_SWAPPING, states=(capacity.STATE_SWAPPING, capacity.STATE_FEW_LEFT), headroom=1), table=_table())
    assert soft["machine"]["issues"] == [], soft["machine"]["issues"]
    unread = _doctor_json(snapshot=capacity.CapacitySnapshot(sampled_at=FIXED_NOW, ok=False, state=capacity.STATE_CRITICAL, runaways=(RUNAWAY,), notes=("no host reading",)), table=_table())
    assert unread["machine"]["issues"] == [] and unread["machine"]["notes"] == ["no host reading"], unread["machine"]

    # No panel holds the lock: "not running", never a guessed footprint.
    gone = _doctor_json(snapshot=_snapshot(), table=_table(), panel_running=False)
    assert gone["machine"]["panel"]["running"] is False and gone["machine"]["panel"]["footprint_bytes"] is None
    with _isolated(snapshot=_snapshot(), table=_table(), panel_running=False):
        _rc, out, _e = _run(["doctor"])
    assert "Panel footprint: not running" in _plain(out)

    # Switched off: no sample, no issue, and the section says so.
    off_iso = dict(bad_iso, settings={"capacity_enabled": False})
    off = _doctor_json(**off_iso)
    assert off["machine"]["enabled"] is False and off["machine"]["issues"] == [] and off["issues_count"] == baseline
    with _isolated(**off_iso):
        _rc, out, _e = _run(["doctor"])
    assert "Switched off (capacity_enabled is false in settings.json)" in _plain(out)


def _health_count(entries: list[tuple[str, str]]) -> int:
    for label, _aid in entries:
        match = re.match(r"Health Summary: (\d+) finding", label)
        if match:
            return int(match.group(1))
    raise AssertionError(f"no Health Summary row in {entries}")


def test_the_doctor_and_the_tui_count_the_same_machine_issues() -> None:
    """`bswap doctor` and the TUI's Doctor submenu keep separate counters (`_doctor_entries`).
    Machine findings counted by one and not the other would make them disagree, so both read
    `_capacity_issues`: the TUI's count moves by exactly the doctor's number of Machine issues."""
    try:
        import claude_swap.tui.dashboard as cswap_dash
        from claude_swap.tui.app import CswapApp
    except Exception as exc:
        raise _Skip(f"claude_swap's TUI is not importable ({type(exc).__name__})")

    def tui_screen() -> Any:
        app = bswap_cli._build_belkins_tui_app(SimpleNamespace(), start="dashboard", detected="dark")
        pushed: list[Any] = []
        orig_push = CswapApp.push_screen
        try:
            CswapApp.push_screen = lambda self, scr, *a, **kw: pushed.append(scr)  # type: ignore[method-assign]
            app.push_screen(cswap_dash.DashboardScreen())
        finally:
            CswapApp.push_screen = orig_push  # type: ignore[method-assign]
        return pushed[0]

    calm_iso = dict(snapshot=_snapshot(), table=_table(panel_mb=90))
    bad_iso = dict(
        snapshot=_snapshot(state=capacity.STATE_CRITICAL, states=(capacity.STATE_CRITICAL,), runaways=(RUNAWAY,),
                           self_footprint=1100 * MIB),
        table=_table(panel_mb=1100),
    )
    with _isolated(**calm_iso):
        screen = tui_screen()
        calm_tui = _health_count(screen._doctor_entries())
        root_ids = [aid for _l, aid in screen._root_entries()]
        binding_keys = {b.key for b in screen.BINDINGS}
    with _isolated(**bad_iso):
        screen = tui_screen()
        bad_entries = screen._doctor_entries()
        cap_entries = screen._capacity_entries()
    doctor_machine = _doctor_json(**bad_iso)["machine"]["issues"]
    assert len(doctor_machine) == 3
    assert _health_count(bad_entries) - calm_tui == len(doctor_machine), (calm_tui, bad_entries)
    assert any(lbl.startswith("Machine: mem!") and aid == "belkins-capacity" for lbl, aid in bad_entries), bad_entries
    assert "belkins-capacity" in root_ids and "M" in binding_keys, (root_ids, binding_keys)
    assert cap_entries[0] == ("Headroom: mem! · memory critical · 18.0 GB already in swap", "capacity-refresh"), cap_entries[0]
    assert cap_entries[-1][1] == "back" and ("Refresh now (one new sample)", "capacity-refresh") in cap_entries

    # The Capacity submenu's actions push and refresh through the same builder.
    with _isolated(**calm_iso):
        screen = tui_screen()
        pushes: list[str] = []
        refreshes: list[Any] = []
        notes: list[str] = []

        async def _push(title: str, _entries: Any) -> None:
            pushes.append(title)

        async def _refresh(entries: Any) -> None:
            refreshes.append(entries)

        screen._push_menu = _push  # type: ignore[method-assign]
        screen._refresh_current_menu = _refresh  # type: ignore[method-assign]
        screen._app_override = SimpleNamespace(notify=lambda msg, **_k: notes.append(str(msg)))  # type: ignore[attr-defined]
        cls = type(screen)
        orig_app = cls.app
        try:
            cls.app = property(lambda self: self._app_override)  # type: ignore[assignment]
            asyncio.run(screen._dispatch("belkins-capacity"))
            asyncio.run(screen._dispatch("capacity-refresh"))
        finally:
            cls.app = orig_app  # type: ignore[assignment]
    assert pushes == ["capacity"] and len(refreshes) == 1 and notes == ["Capacity refreshed"], (pushes, notes)
    assert refreshes[0][0][0].startswith("Headroom: +6 · calm"), refreshes[0][0]


def test_the_capacity_submenu_is_built_from_the_doctor_view() -> None:
    """The submenu (`_capacity_menu_entries`) needs no Textual: its rows are the doctor's view of one
    pass, with the issues on top of the data and a refresh action last."""
    settings = dict(capacity_self_cap_mb=1024, capacity_enabled=True)
    view = {
        "enabled": True,
        "snap": _snapshot(state=capacity.STATE_CRITICAL, states=(capacity.STATE_CRITICAL,), runaways=(RUNAWAY,)),
        "host": None,
        "panel": {"running": True, "pid": PANEL_PID, "footprint": 1100 * MIB},
        "settings": settings,
    }
    view["issues"] = bswap_cli._capacity_issues(view["snap"], settings, 1100 * MIB)
    # The TUI's view carries the control room of the same pass (SPEC-CAPACITY 13.7).
    view["room"] = bswap_cli._capacity_control_room(view["snap"], FLEET_ROWS, settings, now=FIXED_NOW, spend=None)
    entries = bswap_cli._capacity_menu_entries(view)
    labels = [lbl for lbl, _aid in entries]
    assert entries[0] == ("Headroom: mem! · memory critical · 18.0 GB already in swap", "capacity-refresh")
    assert entries[1] == ("Start another: no, memory is critical", "capacity-refresh"), entries[1]
    assert any(lbl.startswith("Memory 60.0 GB wanted of 48.0 GB RAM") for lbl in labels), labels
    assert f"Panel footprint: PID {PANEL_PID} · 1.1 GB (cap 1024 MB)" in labels, labels
    assert any("orbit-7c" in lbl and "600 MB" in lbl for lbl in labels), labels
    assert any("Antigravity" in lbl for lbl in labels) and any("Orbit Browser" in lbl for lbl in labels)
    assert ("RUNAWAYS", "__section__:capacity-runaways") in entries
    assert sum(1 for lbl in labels if lbl.startswith("⚠ Machine:")) == 3, labels
    assert entries[-1] == ("Refresh now (one new sample)", "capacity-refresh")
    off = bswap_cli._capacity_menu_entries(
        {"enabled": False, "snap": None, "host": None, "panel": {}, "issues": [], "settings": {}}
    )
    assert off[0][0].startswith("Capacity is switched off"), off


def test_under_no_reveal_capacity_reads_no_live_process() -> None:
    """Every test runs under CC_USAGE_WIDGET_NO_REVEAL=1. Without the explicit test flag the doctor
    must not sample: the existing doctor tests would read the developer's Mac, and a critical state
    or a runaway there would flip their `ok`. The table below counts every read."""
    reads: list[str] = []

    class _Counting(StaticTable):
        def pids(self):  # type: ignore[override]
            reads.append("pids")
            return super().pids()

        def usage(self, pid: int):  # type: ignore[override]
            reads.append("usage")
            return super().usage(pid)

    counting = _Counting(_procs(panel_mb=1100), _host(pressure=procs.PRESSURE_CRITICAL))
    with _isolated(table=counting, live_flag=None):
        rc, out, _err = _run(["doctor", "--json"])
        _rc2, cap_out, _e = _run(["capacity", "--json"])
    machine = json.loads(out)["machine"]
    assert rc == 0 and reads == [], reads
    assert machine["ok"] is False and machine["issues"] == [], machine
    assert machine["panel"]["running"] is None, machine["panel"]
    assert json.loads(cap_out)["notes"] == ["process readings are not taken under CC_USAGE_WIDGET_NO_REVEAL"]
    # Control: the same table with the flag set IS read, and its critical pressure is an issue.
    with _isolated(table=counting, live_flag="1"):
        _rc, out, _err = _run(["doctor", "--json"])
    assert reads and json.loads(out)["machine"]["state"] == "critical", reads


def test_the_wall_and_the_system_processes_reach_the_command() -> None:
    """SPEC-CAPACITY 15.7: `bswap capacity` prints one line for the compressor's share of what
    macOS allows, and nothing when the counters are unread (no guess); `--json` carries the two
    counters and the share under `machine`, and `system_big` lists root's and other users'
    processes of 1 GB or more by name and two sizes, never a command line."""
    with _isolated(table=_table(_host(wall_used=394_016, wall_limit=1_234_882))):
        rc, out, _err = _run(["capacity"])
        _rc, js, _e = _run(["capacity", "--json"])
    text = _plain(out)
    assert rc == 0 and "Memory limit    compressed memory at 31% of what macOS allows" in text, text
    machine = json.loads(js)["machine"]
    assert (machine["wall_used"], machine["wall_limit"], machine["wall_share"]) == (394_016, 1_234_882, 0.3191), machine
    with _isolated(table=_table()):
        _rc, out_unread, _err = _run(["capacity"])
        _rc, js_unread, _e = _run(["capacity", "--json"])
    assert "Memory limit" not in _plain(out_unread) and "Machine" in _plain(out_unread), "control: the section printed"
    unread = json.loads(js_unread)["machine"]
    assert (unread["wall_used"], unread["wall_limit"], unread["wall_share"]) == (None, None, None), unread
    big = capacity.SystemProc(name="orbitd", footprint=3 * GIB, compressed=1 * GIB, pid=77)
    with _isolated(snapshot=_snapshot(system_big=(big,))):
        _rc, out_big, _err = _run(["capacity"])
        _rc, js_big, _e = _run(["capacity", "--json"])
        _rc, tools_big, _e = _run(["capacity", "tools"])
    doc = json.loads(js_big)
    assert doc["system_big"] == [{"name": "orbitd", "footprint_bytes": 3 * GIB, "compressed_bytes": 1 * GIB}], doc["system_big"]
    for view in (_plain(out_big), _plain(tools_big)):
        assert "System and other users' processes (1 GB or more)" in view and "orbitd" in view, view
        assert re.search(r"orbitd\s+3\.0 GB\s+1\.0 GB compressed", view), view
    # The doctor's critical issue names the cause: at the wall with normal pressure, the words
    # "memory pressure is critical" would be untrue.
    with _isolated(table=_table(_host(wall_used=950, wall_limit=1000))):
        _rc, doctor_out, _e = _run(["doctor", "--json"])
    issues = json.loads(doctor_out)["machine"]["issues"]
    assert issues == [
        "Machine: compressed memory is at 95% of what macOS allows, which ends processes at the limit "
        "(see `bswap capacity` for who holds it)"
    ], issues


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Wave 6 (SPEC 18.4): the doctor's ownership issues and the SwiftBar plugin line
# ---------------------------------------------------------------------------


def test_the_doctor_counts_ownership_trouble_and_names_the_old_plugin_without_an_issue() -> None:
    """A session that moved account, asks which account to use, or lost its thinking needs the
    person: each kind is one issue and one line, counts and slot numbers only, in the text and in
    the JSON's ownership section. The earlier SwiftBar plugin still works, so it gets a line that
    names its file (never a folder: SPEC 18.4 as fixed, review D1) and raises no issue."""
    flagged = (
        fleet_mod.SessionRow(pid=100, cwd="/work/orbit", name="orbit-7c", status="busy", slot=2, pinned=True,
                             account_shifted=True),
        fleet_mod.SessionRow(pid=101, cwd="/work/vega", name="vega-2", status="busy", slot=3, pinned=True,
                             awaiting_account_choice=True, thinking_dropped=True),
    )
    plugin = {"installed": True, "file": "claude-capacity.10s.sh"}
    absent = {"installed": False, "file": None}
    iso = dict(snapshot=_snapshot(), table=_table(panel_mb=90))
    saved = bswap_cli._swiftbar_plugin_view
    try:
        bswap_cli._swiftbar_plugin_view = lambda home=None: absent  # type: ignore[assignment]
        calm = _doctor_json(**iso)
        bswap_cli._swiftbar_plugin_view = lambda home=None: plugin  # type: ignore[assignment]
        with_plugin = _doctor_json(**iso)
        bad = _doctor_json(fleet_rows=flagged, **iso)
        with _isolated(fleet_rows=flagged, **iso):
            _rc, text, _err = _run(["doctor"])
    finally:
        bswap_cli._swiftbar_plugin_view = saved  # type: ignore[assignment]
    assert with_plugin["issues_count"] == calm["issues_count"], "the plugin raised an issue"
    assert with_plugin["swiftbar_plugin"] == plugin and calm["swiftbar_plugin"] == absent
    own = bad["ownership"]
    assert own.get("account_shifted") == {"count": 1, "slots": [2]}, own
    assert own.get("asking") == {"count": 1, "slots": [3]}, own
    assert own.get("thinking_dropped") == {"count": 1, "slots": [3]}, own
    assert calm["ownership"].get("asking") == {"count": 0, "slots": []}, calm["ownership"]
    # The temporary folder's own issues (launchers, PATH) differ in path only: count, then compare ours.
    assert bad["issues_count"] - calm["issues_count"] == 3, (bad["issues"], calm["issues"])
    new = [i for i in bad["issues"] if re.match(r"\d+ sessions? ", i)]
    assert new == ["1 session moved to another account (slot #2)",
                   "1 session is asking which account to use (slot #3)",
                   "1 session is running without their thinking (slot #3)"], new
    plain = _plain(text)
    for line in new:
        assert f"⚠ {line}" in plain, (line, plain)
    assert ("The earlier SwiftBar capacity plugin is still installed; the panel's Capacity replaces it. "
            "Remove claude-capacity.10s.sh from SwiftBar's plugin folder (SwiftBar's menu opens it).") in plain, plain
    assert "rm ~" not in plain and '"remove"' not in json.dumps(with_plugin), plain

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
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
