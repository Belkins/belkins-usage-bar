"""The Capacity contract: what the menu, the CLI and the worker are written against.

``SPEC-CAPACITY.md`` is the design record. This module pins the parts every
other Capacity module leans on, so that a change to one of them fails here
first rather than in four places:

===  =============================================================  =========================================================
 1   memory is footprint, and the headroom figure is arithmetic      :func:`test_headroom_counts_what_can_be_handed_out_without_compressing`
 2   a process is a label and a place, never an argv or a path       :func:`test_a_secret_in_an_argv_or_a_folder_never_reaches_a_snapshot`
 3   the short name is not the tool (SPEC trap 2.5)                  :func:`test_claude_code_is_found_by_argv_not_by_the_short_name`
 4   a pass that cannot read says so and draws no zeros              :func:`test_a_pass_that_cannot_read_says_so`
 5   the worker publishes only what a person can see change          :func:`test_the_display_key_ignores_noise_and_sees_a_step`
 6   the process table reads this very process correctly             :func:`test_the_live_table_reads_this_process`
 7   the modules import with every optional dependency masked        :func:`test_the_modules_import_bare_with_warnings_as_errors`
===  =============================================================  =========================================================

No test here reads a process it did not start: fixtures are a
:class:`~cc_usage_widget.procs.StaticTable` with synthetic names. The live
reads are of this process and of one child it starts and ends itself.

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_capacity_contract.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import capacity, procs  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_BOUNDS, SETTINGS_DEFAULTS, normalize_settings  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
CANARY = "CAPACITY_CANARY_7Q2_do_not_leak"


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


CLAUDE = "/Users/pat/.local/share/claude/versions/9.9.9"


def _fixture(host: HostSample | None = None) -> StaticTable:
    """Two seats of 600 MB and 400 MB (with one child each), one tool, one heavy app."""
    return StaticTable(
        {
            100: _proc(50, 500, ("claude",), CLAUDE, comm="9.9.9"),
            101: _proc(100, 100, ("node", "/opt/mcp/server.js"), "/opt/node/bin/node"),
            200: _proc(50, 300, ("claude", "--resume"), CLAUDE, comm="9.9.9"),
            201: _proc(200, 100, ("python3", "helper.py"), "/usr/bin/python3"),
            300: _proc(1, 2048, ("/Applications/Antigravity.app/Contents/MacOS/Antigravity",), "/Applications/Antigravity.app/Contents/MacOS/Antigravity"),
            400: _proc(1, 3072, ("/Applications/Orbit Browser.app/Contents/MacOS/Orbit",), "/Applications/Orbit Browser.app/Contents/MacOS/Orbit"),
            500: _proc(1, 64, ("/bin/zsh",), "/bin/zsh"),
        },
        host or _host(),
    )


def test_headroom_counts_what_can_be_handed_out_without_compressing() -> None:
    """SPEC 3.2 and trap 2.4. Available is free + purgeable + file-backed pages: 1 + 1 + 5 = 7 GB
    here, and NOT the 12 GB of inactive pages, most of which can only be freed by compressing
    or swapping. With 4 GB kept in reserve and a median seat of 500 MB (600 and 400), six fit."""
    engine = capacity.CapacityEngine(_fixture(), clock=lambda: 1000.0, self_pid=500)
    snap = engine.sample(settings={"capacity_reserve_gb": 4, "capacity_notify_left": 2})
    assert snap.ok is True, snap.notes
    assert snap.machine is not None
    assert snap.machine.available == 7 * GIB, snap.machine.available
    assert snap.per_session == 500 * MIB, snap.per_session
    assert snap.headroom == 6, snap.headroom
    assert snap.state == capacity.STATE_CALM, snap.state
    assert capacity.headroom_token(snap) == "+6"
    # What the user's processes have claimed, footprint and not the halved resident figure.
    assert snap.machine.wanted == (500 + 100 + 300 + 100 + 2048 + 3072 + 64) * MIB, snap.machine.wanted
    # A tighter Mac: 0.5 GB less than the reserve plus two seats leaves room for exactly one.
    tight = capacity.CapacityEngine(_fixture(_host(free=0, purgeable=0, file_backed=4 * GIB + 900 * MIB)), self_pid=500)
    few = tight.sample(settings={"capacity_reserve_gb": 4, "capacity_notify_left": 2})
    assert few.headroom == 1 and few.state == capacity.STATE_FEW_LEFT, (few.headroom, few.state)
    critical = capacity.CapacityEngine(_fixture(_host(pressure=procs.PRESSURE_CRITICAL)), self_pid=500).sample()
    assert critical.state == capacity.STATE_CRITICAL and capacity.headroom_token(critical) == "mem!", critical.state


def test_a_secret_in_an_argv_or_a_folder_never_reaches_a_snapshot() -> None:
    """Trap 2.9: an argv can hold a token and a folder names a client. A snapshot carries a label
    (the runtime and the script it runs) and a place (the folder's own name), nothing more."""
    table = StaticTable(
        {
            100: _proc(50, 500, ("claude", "--api-key", CANARY), CLAUDE, cwd=f"/clients/{CANARY}/orbit", env={"TOKEN": CANARY}),
            101: _proc(100, 100, ("node", "/srv/app/server.js", f"--token={CANARY}", CANARY), "/opt/node/bin/node", cwd=f"/clients/{CANARY}/orbit"),
        },
        _host(),
    )
    snap = capacity.CapacityEngine(table, self_pid=1).sample()
    assert snap.sessions and snap.sessions[0].name == "orbit", snap.sessions
    assert snap.sessions[0].children[0].label == "node server.js", snap.sessions[0].children
    assert CANARY not in repr(snap), "a secret from an argv, a folder or an environment reached the snapshot"
    assert capacity.label_for(("npx", "-y", "@scope/tool", f"--key={CANARY}"), "/usr/local/bin/npx") == "npx tool"
    assert capacity.place_for("/repo/.claude/worktrees/lane-7/pkg") == "lane-7"
    assert capacity.place_for(None) == "unknown folder"


def test_a_label_never_carries_the_text_of_an_argument() -> None:
    """Trap 2.9, one case per route by which an argument's text could become a label. A label
    goes to a menu row, a notification and ``--json``, so the second word is shown only when it
    is a script, a module or a subcommand by the runtime's own grammar: never inline code,
    never the value of an option, never free text standing where a script would be, and never
    a title a process wrote over its own ``argv[0]``."""
    node, py = "/opt/node/bin/node", "/usr/bin/python3"
    leaks: dict[str, tuple[tuple[str, ...], str, str]] = {
        "inline code after -c": (("python3", "-c", f"import os; print('{CANARY}')"), py, "python3 -c"),
        "inline code after -e": (("node", "-e", f"fetch('https://x.example/?t={CANARY}')"), node, "node -e"),
        "inline code after --eval": (("node", "--eval", CANARY), node, "node --eval"),
        "the value of an option": (("node", "--api-key", CANARY, "/srv/app/server.js"), node, "node server.js"),
        "an option's value with a slash in it": (("node", "--token", f"abc/{CANARY}", "/srv/app/server.js"), node, "node server.js"),
        "an option's value and no script": (("node", "--token", CANARY), node, "node"),
        "free text where a script would be": (("python3", '{"key": "%s"}' % CANARY), py, "python3"),
        "a URL with a query where a script would be": (("python3", f"https://x.example/hook?token={CANARY}"), py, "python3"),
        "a module name that is not one": (("python3", "-m", f"x;{CANARY}"), py, "python3 -m"),
        "a title written over argv[0]": ((f"worker: token={CANARY}",), "/opt/tools/bin/worker", "worker"),
        "a title with spaces over argv[0]": ((f"worker {CANARY} idle",), "/opt/tools/bin/worker", "worker"),
        "a title with spaces and no image path to fall back on": ((f"worker {CANARY} idle",), "", "?"),
        "a launcher's second word": (("npx", "vitest", f"{CANARY} more"), "/usr/local/bin/npx", "npx vitest"),
        # Found in review: the last segment of a URL is a plain word, and often the password.
        "a secret in a URL's path": (("python3", f"https://x.example/hook/{CANARY}"), py, "python3"),
        "a package's URL argument": (("npx", "-y", "mcp-remote", f"https://n8n.example.com/mcp/{CANARY}"), "/usr/local/bin/npx", "npx mcp-remote"),
        "a package's bare argument": (("npx", "mcp-tool", CANARY), "/usr/local/bin/npx", "npx mcp-tool"),
        "credentials before a host": (("node", f"user:{CANARY}@db.example/x"), node, "node"),
        "a URL after a launcher's verb": (("uv", "run", f"https://x.example/{CANARY}.py"), "/opt/bin/uv", "uv run"),
        # Found in the second review: the argument AFTER inline code is that code's own, free text.
        "the argument after node -p": (("node", "-p", "process.argv[1]", CANARY), node, "node -p"),
        "the argument after node -pe": (("node", "-pe", "1", CANARY), node, "node -pe"),
        "the argument after node --print": (("node", "--print", "x", CANARY), node, "node --print"),
        "the argument after a flag cluster ending in c": (("python3", "-Ic", "import sys", CANARY), py, "python3 -Ic"),
        "a phrase with a slash is not a path": (("python3", f"run the thing/{CANARY}"), py, "python3"),
        "a path whose last part has a space": (("python3", f"/tmp/x y/{CANARY} z"), py, "python3"),
    }
    for route, (argv, path, expected) in leaks.items():
        label = capacity.label_for(argv, path)
        # A label is cut at 48 characters, so look for a fragment: half a secret is a leak too.
        assert "CANARY" not in label, (route, label)
        assert label == expected, (route, label)

    # What a label is FOR must survive the rule: the runtime and what it runs.
    kept: dict[tuple[str, ...], tuple[str, str]] = {
        ("node", "--max-old-space-size=8192", "/x/node_modules/.bin/vitest", "run"): (node, "node vitest"),
        ("node", "--experimental-vm-modules", "/x/node_modules/.bin/jest"): (node, "node jest"),
        ("python3", "-u", "manage.py", "runserver"): (py, "python3 manage.py"),
        ("python3", "-W", "error", "/srv/tools/report.py"): (py, "python3 report.py"),
        ("python3", "-m", "http.server", "8000"): (py, "python3 -m http.server"),
        ("java", "-jar", "/srv/app/orbit.jar"): ("/usr/bin/java", "java orbit.jar"),
        ("uv", "run", "--with", "rumps", "python", "x.py"): ("/opt/bin/uv", "uv run python"),
        ("npx", "--yes", "vitest", "run"): ("/usr/local/bin/npx", "npx vitest"),
        ("npm", "run", "dev", "--", "--port", "3000"): ("/usr/local/bin/npm", "npm run dev"),
        ("pnpm", "exec", "tsc", "--noEmit"): ("/usr/local/bin/pnpm", "pnpm exec tsc"),
        ("bun", "run", "dev"): ("/opt/bin/bun", "bun run dev"),
        ("yarn", "dev"): ("/usr/local/bin/yarn", "yarn dev"),
        # A folder with a space in its name is ordinary on a Mac; the script's name must survive it.
        ("node", "/home/pat/AI Products /orbit/server.js"): (node, "node server.js"),
        ("python3", "/home/pat/Library/Application Support/orbit/run.py"): (py, "python3 run.py"),
        ("node", "./my app/build/index.js"): (node, "node index.js"),
        ("claude",): ("/home/pat/.local/share/claude/versions/9.9.9", "claude"),
        ("-zsh",): ("/bin/zsh", "-zsh"),
        ("/Applications/Orbit.app/Contents/Frameworks/Orbit Helper (Renderer).app/Contents/MacOS/Orbit Helper (Renderer)", "--type=renderer"): (
            "/Applications/Orbit.app/Contents/Frameworks/Orbit Helper (Renderer).app/Contents/MacOS/Orbit Helper (Renderer)",
            "Orbit Helper (Renderer)",
        ),
        # The framework build of Python calls itself `Python`: still a runtime, still shows its script.
        ("/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python", "/srv/hooks/guard.py"): (
            "/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python",
            "Python guard.py",
        ),
        (): ("/usr/libexec/orbitd", "orbitd"),
    }
    for argv, (path, expected) in kept.items():
        assert capacity.label_for(argv, path) == expected, (argv, capacity.label_for(argv, path))
    assert capacity.label_for((), "") == "?" and capacity.label_for(None, None) == "?"
    assert len(capacity.label_for(("x" * 30 + ".bin",), "/opt/" + "y" * 80)) <= 48
    assert capacity.is_dev_tool((), "/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python")

    # And through the engine: a seat whose children carry the canary in each of those places.
    children = {
        101 + index: _proc(100, 50, argv, path, cwd="/work/orbit")
        for index, (argv, path, _expected) in enumerate(leaks.values())
    }
    table = StaticTable({100: _proc(50, 500, ("claude",), CLAUDE, cwd="/work/orbit"), **children}, _host())
    snap = capacity.CapacityEngine(table, self_pid=1).sample()
    assert snap.sessions and snap.sessions[0].procs == 1 + len(leaks), snap.sessions
    assert "CANARY" not in repr(snap), "an argument's text reached the snapshot through a label"


def test_claude_code_is_found_by_argv_not_by_the_short_name() -> None:
    """Trap 2.5 (SPEC E4): the kernel's short name for the CLI is its version file's name. The
    fixture's seats have ``comm`` ``9.9.9`` and are still two sessions; a process merely NAMED
    claude by the kernel is not one."""
    table = _fixture()
    snap = capacity.CapacityEngine(table, self_pid=500).sample()
    assert [s.pid for s in snap.sessions] == [100, 200], [s.pid for s in snap.sessions]
    assert [s.footprint for s in snap.sessions] == [600 * MIB, 400 * MIB]
    assert [s.procs for s in snap.sessions] == [2, 2]
    assert capacity.is_claude_code(("claude",), "") and capacity.is_claude_code((), CLAUDE)
    assert not capacity.is_claude_code(("/usr/bin/vim", "claude.md"), "/usr/bin/vim")
    # The fleet's own name and status win over the folder's name.
    named = capacity.CapacityEngine(table, self_pid=500).sample(
        [SimpleNamespace(pid=200, name="orbit-7c", status="waiting", cwd="/work/orbit")]
    )
    by_pid = {s.pid: s for s in named.sessions}
    assert (by_pid[200].name, by_pid[200].status) == ("orbit-7c", "waiting"), by_pid[200]
    assert by_pid[100].name == "orbit" and by_pid[100].status == "", by_pid[100]
    # Tools and other heavy apps are apart from the seats, by footprint.
    assert [(g.key, g.footprint) for g in snap.tools] == [("antigravity", 2048 * MIB)], snap.tools
    assert [(g.label, g.footprint) for g in snap.other_apps] == [("Orbit Browser", 3072 * MIB)], snap.other_apps


def test_a_pass_that_cannot_read_says_so() -> None:
    """The honesty rule (SPEC 3.3): no host reading means ``ok=False`` and a note, and no
    figure is invented. The token is empty, not ``+0``."""
    snap = capacity.CapacityEngine(StaticTable({}, None), self_pid=1).sample()
    assert snap.ok is False and snap.notes, snap
    assert snap.machine is None and snap.headroom is None
    assert capacity.headroom_token(snap) == ""
    assert capacity.headroom_token(None) == ""
    monitor = capacity.CapacityMonitor(settings=lambda: {}, table=StaticTable({}, None))
    first = monitor.refresh()
    assert first is not None and first.ok is False


def test_the_display_key_ignores_noise_and_sees_a_step() -> None:
    """SPEC 4.2 / trap 2.8: every publish rebuilds the whole menu, so the monitor hands back the
    SAME object while nothing a person can see has moved, and a new one when it has."""
    clock = [1000.0]
    host = [_host()]

    class _Table(StaticTable):
        def host(self) -> HostSample | None:  # the fixture's host can be swapped between passes
            return host[0]

    table = _Table(dict(_fixture()._procs), host[0])
    monitor = capacity.CapacityMonitor(settings=lambda: {"capacity_reserve_gb": 4}, table=table, clock=lambda: clock[0])
    first = monitor.refresh()
    assert first is not None and first.headroom == 6
    clock[0] += 10
    host[0] = _host(free=1 * GIB + 3 * MIB)  # 3 MB of noise: nothing a person can see
    assert monitor.refresh() is first
    clock[0] += 10
    host[0] = _host(file_backed=4 * GIB)  # a gigabyte less to hand out: the figure drops to 4
    second = monitor.refresh()
    assert second is not first and second is not None and second.headroom == 4, second
    clock[0] += 10
    assert monitor.refresh(force=True) is not second


_CHILD = (
    "import sys, time\n"
    "block = bytearray(48 * 1024 * 1024)\n"
    "for i in range(0, len(block), 4096):\n"
    "    block[i] = 1\n"                       # touch every page: 48 MB of this process's own memory
    "sys.stdout.write('up\\n'); sys.stdout.flush()\n"
    "time.sleep(60)\n"
)


def test_the_live_table_reads_a_process_whose_answers_are_known() -> None:
    """The only live reads in this module: this process, and a child it starts itself with an
    argv, an environment, a folder and a 48 MB buffer chosen here. Each answer is known, so a
    wrong offset in a ctypes layout fails here instead of printing a plausible wrong figure
    (found in review: a bound like "between 1 MB and 2 GB" passes with the neighbouring field
    too). The child is needed for the argv and the environment: the kernel keeps the ones a
    process STARTED with, so what a test puts in ``os.environ`` later is not there to be read.
    The footprint's own meaning (compressed pages included) was checked by hand against
    Activity Monitor on 4 Dec 2026; here it is held to the buffer's size and told apart from the
    resident figure beside it in the struct."""
    table = procs.default_table()
    if sys.platform != "darwin":
        assert table is None
        return
    assert table is not None
    marker = "capacity-contract-marker-7Q2"
    with tempfile.TemporaryDirectory() as made:
        folder = os.path.realpath(made)
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD, marker],
            cwd=folder,
            env={"CAPACITY_PROBE_MARK": marker, "PATH": "/usr/bin:/bin"},
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert child.stdout is not None and child.stdout.readline().strip() == "up", "the child did not start"
            now, pid = time.time(), child.pid
            info = table.info(pid)
            assert info is not None, "the child could not be read"
            assert (info.ppid, info.uid, info.ruid) == (os.getpid(), UID, UID), info
            assert 0 <= now - info.start_us / 1e6 < 60, (now, info.start_us)
            assert table.cwd(pid) == folder, table.cwd(pid)
            argv = table.argv(pid)
            assert argv is not None and argv[1] == "-c" and argv[-1] == marker and len(argv) == 4, argv
            assert table.env_value(pid, "CAPACITY_PROBE_MARK") == marker
            assert table.env_value(pid, "CAPACITY_NO_SUCH_VARIABLE") is None
            # The image the kernel names. A framework build re-executes itself as
            # ``Python.app/Contents/MacOS/Python``, so the answer is either the interpreter that
            # was asked for or that one: an existing Python image either way, never a neighbour's field.
            image = os.path.realpath(table.path(pid) or "")
            assert os.path.isfile(image) and os.path.basename(image).lower().startswith("python"), image
            assert image == os.path.realpath(sys.executable) or "Python.app/Contents/MacOS" in image, image
            usage = table.usage(pid)
            assert usage is not None and usage.cpu_ns > 0, usage
            ps = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
            rss = int(ps.stdout.strip()) * 1024  # the resident size by another reader
            assert abs(usage.resident - rss) <= 0.25 * rss, (usage.resident, rss)
            assert 48 * MIB <= usage.footprint < 96 * MIB, usage.footprint
            assert usage.footprint != usage.resident, "the footprint reads the resident field"
        finally:
            child.kill()
            child.wait(timeout=10)
    me = os.getpid()
    mine = table.info(me)
    assert mine is not None and mine.ppid == os.getppid() and mine.uid == UID, mine
    assert table.cwd(me) == os.getcwd() and me in table.pids()
    host = table.host()
    assert host is not None
    assert host.ram_total == os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"), host.ram_total
    assert host.ncpu == os.cpu_count() and host.cpu_total_ticks > host.cpu_idle_ticks > 0, host
    assert 0 < host.free + host.purgeable + host.file_backed < host.ram_total
    assert table.info(2**22 + 12345) is None and table.usage(2**22 + 12345) is None


def test_the_modules_import_bare_with_warnings_as_errors() -> None:
    """The CLI runs on a bare interpreter: both modules must import with ``rumps`` and
    ``claude_swap`` masked, under ``-W error``, and the settings they add must normalise."""
    code = (
        "import sys\n"
        "sys.modules['claude_swap'] = None\n"
        "sys.modules['rumps'] = None\n"
        "from cc_usage_widget import apps, capacity, capacity_stop, heavy_queue, procs, room, session_end\n"
        "from cc_usage_widget import needs, vendors\n"
        "from cc_usage_widget import mcp\n"
        "from cc_usage_widget import containers, tuning\n"
        "from cc_usage_widget import codex_sessions, needs, vendors\n"
        "assert 'AppKit' not in sys.modules and 'objc' not in sys.modules, 'apps loaded AppKit at import'\n"
        "assert 'cc_usage_widget.app' not in sys.modules, 'an engine module pulled in the app'\n"
        "print('ok', capacity.STATE_PRECEDENCE[0])\n"
    )
    done = subprocess.run(
        [sys.executable, "-W", "error", "-c", code],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0 and done.stdout.strip() == "ok critical", (done.stdout, done.stderr)
    for key, expected in (
        ("capacity_enabled", True),
        ("capacity_interval_seconds", 10),
        ("capacity_reserve_gb", 4),
        ("capacity_notify_left", 2),
        ("capacity_notifications_enabled", True),
        ("capacity_notify_soft_states", False),
        ("capacity_self_cap_mb", 1024),
        # 19.5: the doctor's budget line for the panel's own footprint, a warning below the cap.
        ("capacity_self_budget_mb", 150),
    ):
        assert SETTINGS_DEFAULTS[key] == expected, (key, SETTINGS_DEFAULTS.get(key))
    assert SETTINGS_BOUNDS["capacity_interval_seconds"] == (5, 300)
    clamped = normalize_settings({"capacity_interval_seconds": 1, "capacity_self_cap_mb": 10})
    assert (clamped["capacity_interval_seconds"], clamped["capacity_self_cap_mb"]) == (5, 256), clamped
    assert normalize_settings({"capacity_self_budget_mb": "lots"})["capacity_self_budget_mb"] == 150


# ---------------------------------------------------------------------------
# The Stop slice (SPEC 4.5, 4.10, 12): what four lanes are coding against.
# ---------------------------------------------------------------------------


def test_the_stop_contract_keeps_its_names_and_literals() -> None:
    """The menu, the worker, the CLI and the engine are built in parallel against these names.
    A rename here breaks the other three without a failing test of their own, so every literal
    two lanes exchange is written out."""
    from dataclasses import fields

    from cc_usage_widget import capacity_stop

    assert capacity.LEFTOVER_CLASSES == ("proven", "likely", "big", "listed")
    assert capacity.LEFTOVER_ATTENTION == frozenset({"proven", "likely", "big"})
    assert set(capacity.LEFTOVER_WORDS) == set(capacity.LEFTOVER_CLASSES)
    assert (capacity.STOP_STATE_NONE, capacity.STOP_STATE_STOPPING, capacity.STOP_STATE_STILL_RUNNING) == (
        "",
        "stopping",
        "still_running",
    )
    assert capacity.STOP_GRACE_SECONDS == 5.0
    assert capacity.BIG_LEFTOVER_FLOOR == 1024**3
    assert capacity.LIKELY_MIN_AGE_SECONDS == 600.0
    assert capacity.HEADROOM_WINDOW_SECONDS == 180.0
    assert capacity.REFUSALS == (
        "gone",
        "changed",
        "not_mine",
        "pid1",
        "panel",
        "session_root",
        "launchd_job",
        "terminal",
        "shared_daemon",
        "app_main",
        "has_parent",
        "not_dev_tool",
        "origin_unread",
        "in_use_below",
    )
    assert [f.name for f in fields(capacity.Leftover)] == [
        "pid",
        "start_us",
        "label",
        "klass",
        "evidence",
        "footprint",
        "procs",
        "age_seconds",
        "session",
        "stop_state",
        "heavy",
    ]
    assert [f.name for f in fields(capacity.Verdict)] == [
        "pid",
        "start_us",
        "stoppable",
        "klass",
        "refusal",
        "label",
        "evidence",
        "members",
        "footprint",
    ]
    snapshot_fields = [f.name for f in fields(capacity.CapacitySnapshot)]
    assert "leftovers" in snapshot_fields and "headroom_now" in snapshot_fields
    assert [f.name for f in fields(capacity_stop.StopResult)] == [
        "outcome",
        "pid",
        "start_us",
        "label",
        "refusal",
        "signalled",
        "skipped",
        "message",
    ]
    assert (
        capacity_stop.OUTCOME_SENT,
        capacity_stop.OUTCOME_REFUSED,
        capacity_stop.OUTCOME_SUPPRESSED,
        capacity_stop.OUTCOME_FAILED,
    ) == ("sent", "refused", "suppressed", "failed")
    for code in capacity.REFUSALS:
        sentence = capacity_stop.refusal_sentence(code)
        assert sentence and sentence != capacity_stop.refusal_sentence("no such code"), code
    for name in ("judge", "identity", "note_stop"):
        assert callable(getattr(capacity.CapacityEngine, name)) and callable(getattr(capacity.CapacityMonitor, name)), name


def test_the_wave_7_capacity_fields_keep_their_names_and_order() -> None:
    """SPEC-CAPACITY 19.1, 19.2 and 19.5: the worker, the view, the command line and the tuning
    counters read these fields by name while they are built in parallel, and each was added as
    the LAST field so a positional reader of the older fields is not moved."""
    from dataclasses import fields

    assert [f.name for f in fields(capacity.SessionLoad)] == [
        "pid", "start_us", "name", "status", "headless", "footprint", "resident", "cpu_pct", "procs",
        "children", "growth_mb_min", "kids",
    ]  # fmt: skip
    # E1 of the wave 7 join: the two counts named performance and efficiency are gone (the
    # build Mac names its levels Super and Performance); one field holds the Mac's own names.
    assert [f.name for f in fields(capacity.Machine)][-2:] == ["load15", "core_kinds"]
    assert "cores_performance" not in [f.name for f in fields(capacity.Machine)]
    assert "cores_efficiency" not in [f.name for f in fields(capacity.Machine)]
    assert [f.name for f in fields(capacity.CapacitySnapshot)][-1] == "dev_counts"
    blank = capacity.Machine(ram_total=1, wanted=0, available=0)
    assert (blank.load15, blank.core_kinds) == (None, ()), "unread is None or empty, not 0"
    assert capacity.SessionLoad(pid=1, start_us=1, name="orbit").kids == ()
    assert capacity.CapacitySnapshot(sampled_at=0.0).dev_counts == ()


def test_a_token_is_an_identity_and_a_bare_pid_is_not() -> None:
    """A pid alone can belong to another process by the time a person presses return (trap
    2.2), so the CLI's token carries the start time and a bare number is refused."""
    from cc_usage_widget import capacity_stop

    left = capacity.Leftover(pid=4321, start_us=1796377405706000, label="node vitest", klass="listed", evidence="detached")
    assert left.token == "4321.1796377405706000" == capacity_stop.format_token(4321, 1796377405706000)
    assert capacity_stop.parse_token(" 4321.1796377405706000 ") == (4321, 1796377405706000)
    for bad in ("4321", "4321.", ".17", "4321.0", "0.17", "-4.17", "4321.17.3", "4321,17", "abc.def", "", "4321.1e3", "４３２１.17"):
        assert capacity_stop.parse_token(bad) is None, bad


def test_a_folder_that_cannot_be_read_is_not_a_folder_that_is_gone() -> None:
    """A panel run by launchd can be refused a look inside ~/Desktop on a Mac that has not
    granted it. ``os.path.isdir`` says False for that, which would call every process working
    there a "folder deleted" leftover and offer it for stopping. Only "no such file" and "not
    a directory" mean gone."""

    def raising(exc: BaseException):
        def stat(_path: str) -> None:
            raise exc

        return stat

    assert capacity.folder_state("/work/orbit", stat=lambda _p: None) == "exists"
    assert capacity.folder_state("/work/orbit", stat=raising(FileNotFoundError(2, "gone"))) == "gone"
    assert capacity.folder_state("/work/orbit/x", stat=raising(NotADirectoryError(20, "not a dir"))) == "gone"
    assert capacity.folder_state("/work/orbit", stat=raising(PermissionError(1, "not permitted"))) == "unknown"
    assert capacity.folder_state("/work/orbit", stat=raising(OSError(5, "input/output error"))) == "unknown"
    assert capacity.folder_state(None) == "unknown" and capacity.folder_state("") == "unknown"
    with tempfile.TemporaryDirectory() as real:
        assert capacity.folder_state(real) == "exists"
        assert capacity.folder_state(os.path.join(real, "never-made")) == "gone"


def test_leftovers_are_shown_proven_first_then_by_size() -> None:
    def left(pid: int, klass: str, mb: int) -> capacity.Leftover:
        return capacity.Leftover(pid=pid, start_us=1, label="node", klass=klass, evidence="x", footprint=mb * MIB)

    rows = [left(1, "listed", 900), left(2, "big", 3000), left(3, "likely", 40), left(4, "proven", 20), left(5, "proven", 700)]
    assert [row.pid for row in sorted(rows, key=capacity.leftover_sort_key)] == [5, 4, 2, 3, 1]


def test_a_stop_is_refused_without_a_fresh_verdict_and_signals_nothing_in_a_test_run() -> None:
    """The properties every lane leans on. Nothing is signalled unless the verdict taken at
    that moment says stoppable. With no killer given, a process that runs under
    ``CC_USAGE_WIDGET_NO_REVEAL`` signals nothing: a fixture's pids are invented numbers that
    a real process may hold, and there is no argument that switches this off. And a signal
    never goes to pid 1 or below, which would address launchd or a whole process group."""
    import signal

    from cc_usage_widget import capacity_stop

    assert not hasattr(capacity_stop, "default_killer"), "the real killer must not be a public name"
    sent: list[tuple[int, int]] = []
    record = lambda p, s: sent.append((p, s))  # noqa: E731
    yes = capacity.Verdict(700, 9, stoppable=True, klass="listed", label="node", evidence="detached", members=((700, 9), (701, 9)))
    no = capacity.Verdict(700, 9, refusal="terminal", label="node")

    refused = capacity_stop.stop(700, 9, judge=lambda _p, _s: no, killer=record)
    assert (refused.outcome, refused.refusal, sent) == ("refused", "terminal", []), refused
    refused = capacity_stop.force_stop(700, 9, judge=lambda _p, _s: no, identity=lambda _p: 9, killer=record)
    assert (refused.outcome, refused.refusal, sent) == ("refused", "terminal", []), refused

    # The real killer is swapped for a recorder for this whole block, so that neither the code
    # under test nor a bug planted in it can reach a real process: 700 may be one.
    before = os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
    real_kill = capacity_stop._os_kill
    reached: list[tuple[int, int]] = []
    capacity_stop._os_kill = lambda p, s: reached.append((p, s))  # type: ignore[assignment]
    try:
        os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = "1"
        quiet = capacity_stop.stop(700, 9, judge=lambda _p, _s: yes)
        loud = capacity_stop.force_stop(700, 9, judge=lambda _p, _s: yes, identity=lambda _p: 9)
        assert reached == [], f"a test run with no killer given reached the real one: {reached}"
        # Outside a test run the same call does use it: the switch is the only thing in the way.
        del os.environ["CC_USAGE_WIDGET_NO_REVEAL"]
        live = capacity_stop.stop(700, 9, judge=lambda _p, _s: yes)
        assert live.ok and reached == [(700, signal.SIGTERM)], (live, reached)
    finally:
        capacity_stop._os_kill = real_kill  # type: ignore[assignment]
        if before is None:
            os.environ.pop("CC_USAGE_WIDGET_NO_REVEAL", None)
        else:
            os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = before
    assert quiet.outcome == loud.outcome == "suppressed" and not quiet.ok and not loud.ok, (quiet, loud)

    done = capacity_stop.stop(700, 9, judge=lambda _p, _s: yes, killer=record)
    assert done.ok and sent == [(700, signal.SIGTERM)], (done, sent)
    del sent[:]
    forced = capacity_stop.force_stop(700, 9, judge=lambda _p, _s: yes, identity=lambda p: 9 if p == 700 else 10, killer=record)
    assert sent == [(700, signal.SIGKILL)] and forced.skipped == ((701, 9),), (forced, sent)
    del sent[:]
    for low in (1, 0, -1, -700):
        aimed = capacity.Verdict(low, 9, stoppable=True, klass="listed", label="node", members=((low, 9),))
        result = capacity_stop.stop(low, 9, judge=lambda _p, _s, v=aimed: v, killer=record)
        forced = capacity_stop.force_stop(low, 9, judge=lambda _p, _s, v=aimed: v, identity=lambda _p: 9, killer=record)
        assert not result.ok and not forced.ok and sent == [], (low, result, forced, sent)
        # Two layers, each tested by itself. The actions refuse by name whatever the verdict says ...
        assert (result.outcome, result.refusal, forced.outcome, forced.refusal) == ("refused", "pid1", "refused", "pid1"), (low, result, forced)
        # ... and the one place a signal leaves from refuses again, for a caller that forgot.
        try:
            capacity_stop._send(record, low, signal.SIGTERM)
        except OSError:
            pass
        else:
            raise AssertionError(f"_send let a signal go to pid {low}")
        assert sent == [], (low, sent)
    # A child of 1 or below in a tree is skipped, and the rest of the tree is still ended.
    odd = capacity.Verdict(700, 9, stoppable=True, klass="listed", label="node", members=((700, 9), (0, 9), (1, 9), (701, 9)))
    forced = capacity_stop.force_stop(700, 9, judge=lambda _p, _s: odd, identity=lambda _p: 9, killer=record)
    assert sent == [(701, signal.SIGKILL), (700, signal.SIGKILL)] and set(forced.skipped) == {(0, 9), (1, 9)}, (forced, sent)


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
