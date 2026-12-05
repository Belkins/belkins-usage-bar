#!/usr/bin/env python3
"""Capacity Stop, end to end: a click in the menu to a signal, across the lanes that were built apart.

The menu side was tested against a recording ``submit`` and the worker against payloads written
in its own tests. Each end was green alone. This file joins them with the real objects: the
app's own handlers build the sheet and the payload, the real worker validates it and takes its
fresh verdict from the real engine over a synthetic process table, and only the killer is a
recorder. So a payload the worker would refuse as malformed, a field one side renamed, or a
sheet answered "no" that still signals, fails here.

Nothing here can signal a real process: the pids are invented, the killer is a recorder set on
the worker, and the test environment switches the real one off besides (SPEC-CAPACITY 4.10).

Run: ``CC_USAGE_WIDGET_NO_REVEAL=1 python tests/test_capacity_stop_e2e.py``
"""

from __future__ import annotations

import os
import signal
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder, never signal, from a test

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import capacity, themes  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
START = 1_796_000_000_000_000  # an invented start time, in microseconds
NODE = "/opt/node/bin/node"
HERE = str(Path(__file__).resolve().parent)
"""A folder that exists. The monitor checks a leftover's folder on the real disk, and a made-up
path would read as "folder deleted" and change the class under test."""
TERM, KILL = int(signal.SIGTERM), int(signal.SIGKILL)


def _host() -> HostSample:
    return HostSample(
        ram_total=48 * GIB, free=10 * GIB, purgeable=1 * GIB, inactive=2 * GIB, file_backed=3 * GIB,
        compressor_occupied=2 * GIB, compressor_stored=6 * GIB, swap_used=0, swap_total=0,
        ncpu=8, thermal="nominal", disk_free=100 * GIB, disk_total=500 * GIB,
    )  # fmt: skip


def _proc(ppid: int, mb: int, argv: tuple[str, ...], pid: int, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(
        ppid=ppid, uid=UID, ruid=UID, start_us=START + pid, footprint=mb * MIB, resident=mb * MIB // 2,
        argv=argv, path=NODE, cwd=HERE, env={"XPC_SERVICE_NAME": "0"},
    )  # fmt: skip
    row.update(over)
    return row


def _table() -> StaticTable:
    """A 1.3 GB test runner with two workers and a grandchild, left to launchd (big), and a
    small detached server (listed). 760 sits on a terminal and is never offered."""
    return StaticTable(
        {
            700: _proc(1, 700, ("node", "/work/orbit/node_modules/.bin/vitest"), 700),
            701: _proc(700, 400, ("node", "/work/orbit/worker.js"), 701),
            702: _proc(701, 100, ("node", "/work/orbit/child.js"), 702),
            703: _proc(700, 100, ("node", "/work/orbit/worker.js"), 703),
            710: _proc(1, 60, ("node", "/work/orbit/server.js"), 710),
            760: _proc(1, 60, ("node", "/work/orbit/repl.js"), 760, tdev=0x10000003),
        },
        _host(),
    )


class _Rig:
    """The real app and the real worker, joined; the clock, the table and the killer are ours."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.wall = [1_800_000_000.0]
        self.mono = [50_000.0]
        self.sent: list[tuple[int, int]] = []
        self.asked: list[tuple[str, str, str]] = []
        self.submitted: list[tuple[str, Any]] = []
        self.published: list[Any] = []
        self.table = _table()
        settings = normalize_settings({**SETTINGS_DEFAULTS, "capacity_notifications_enabled": False})

        def confirm(title: str, message: str, ok: str = "OK") -> bool:
            self.asked.append((title, message, ok))
            return self.answer

        self.app = app_mod.CCUsageWidgetApp(settings=settings, sources=(), confirm=confirm)
        monitor = capacity.CapacityMonitor(settings=lambda: settings, table=self.table, clock=lambda: self.wall[0])
        self.worker = app_mod.BackgroundWorker(
            publish=self.published.append,
            snapshot=app_mod.UiSnapshot(settings=settings),
            sources=(),
            capacity=monitor,
        )
        self.worker._capacity_killer = lambda pid, sig: self.sent.append((int(pid), int(sig)))
        self.worker._capacity_monotonic = lambda: self.mono[0]

        def submit(name: str, payload: Any = None) -> None:
            # What the app enqueues is run by the real worker at once, exactly as it was sent.
            self.submitted.append((name, payload))
            self.worker._handle_command((name, payload))

        self.app._worker.submit = submit  # type: ignore[method-assign]
        self.app._after_menu = lambda fn: fn()  # type: ignore[method-assign]
        self.worker._run_capacity_job(force=True)

    def advance(self, seconds: float) -> None:
        self.wall[0] += seconds
        self.mono[0] += seconds

    def snap(self) -> Any:
        return self.worker._snapshot

    def left(self, pid: int) -> Any:
        for left in self.snap().capacity.leftovers:
            if left.pid == pid:
                return left
        return None


def test_a_click_reaches_the_killer_as_a_polite_stop_for_the_root_only() -> None:
    """The whole path of a Stop: the row the worker drew, the app's sheet, the payload the app
    builds, the worker's validation and fresh verdict, one SIGTERM to the root."""
    rig = _Rig(answer=True)
    big = rig.left(700)
    assert big is not None and (big.klass, big.procs) == ("big", 4), rig.snap().capacity.leftovers
    assert rig.left(760) is None, "a process on a terminal must never be drawn"
    assert rig.app._on_capacity_stop((big,)) is True
    assert rig.submitted == [("capacity_stop", ((700, START + 700),))], rig.submitted
    assert rig.sent == [(700, TERM)], rig.sent
    title, message, ok = rig.asked[0]
    assert "node vitest" in title and "1.3 GB" in message and "4 processes" in message and ok == "Stop", rig.asked
    assert "/work/" not in title + message and "node_modules" not in title + message, (title, message)
    assert HERE not in title + message and "detached, 46 d" in message, (title, message)
    assert rig.left(700).stop_state == "stopping", rig.left(700)
    # While a Stop is under way the same row offers nothing: a second click sends nothing.
    assert rig.app._on_capacity_stop((rig.left(700),)) is False and len(rig.sent) == 1, rig.sent


def test_a_no_signals_nothing_and_sends_nothing() -> None:
    rig = _Rig(answer=False)
    assert rig.app._on_capacity_stop((rig.left(700),)) is False
    assert (rig.submitted, rig.sent) == ([], []), (rig.submitted, rig.sent)
    assert len(rig.asked) == 1, "the person was asked once"


def test_the_default_layouts_pill_goes_the_same_way() -> None:
    """The default layout's Stop is the pill on the Mac strip, reached through the theme's
    actions: the same handler, the same payload, the same single signal."""
    rig = _Rig(answer=True)
    snap = rig.snap()
    actions = rig.app._theme_actions(snap)
    block = belkins_theme._hub_capacity_strip_block(snap, actions)
    assert block is not None and "Stop" in block.ax, getattr(block, "ax", None)
    actions.capacity_stop((rig.left(700),))
    assert rig.sent == [(700, TERM)] and rig.submitted[0][0] == "capacity_stop", (rig.sent, rig.submitted)


def test_a_process_that_ignores_the_stop_is_offered_a_force_stop_that_ends_the_tree_leaves_first() -> None:
    """Five seconds after a Stop the process is still there (the recorder ends nothing): the row
    turns to "still running", the app offers Force stop behind its own sheet, and the worker
    sends SIGKILL to the tree its fresh verdict names, the leaves first and the root last."""
    rig = _Rig(answer=True)
    assert rig.app._on_capacity_force_stop(rig.left(700)) is False, "Force stop is never the first step"
    rig.app._on_capacity_stop((rig.left(700),))
    del rig.sent[:], rig.asked[:], rig.submitted[:]
    rig.advance(6.0)
    rig.worker._run_capacity_job(force=True)
    still = rig.left(700)
    assert still.stop_state == "still_running" and themes.leftover_action(still) == "force", still
    # A "no" to this second sheet ends nothing: Force stop is confirmed by itself, every time.
    rig.answer = False
    assert rig.app._on_capacity_force_stop(still) is False
    assert (rig.submitted, rig.sent, len(rig.asked)) == ([], [], 1), (rig.submitted, rig.sent, rig.asked)
    del rig.asked[:]
    rig.answer = True
    assert rig.app._on_capacity_force_stop(still) is True
    assert rig.submitted == [("capacity_force_stop", (700, START + 700))], rig.submitted
    assert [sig for _pid, sig in rig.sent] == [KILL] * 4, rig.sent
    order = [pid for pid, _sig in rig.sent]
    assert order[-1] == 700 and order.index(702) < order.index(701), order
    title, message, ok = rig.asked[0]
    assert ok == "Force stop" and "node vitest" in title and "lost" in message, rig.asked


def test_a_pid_reused_between_the_row_and_the_click_is_not_signalled() -> None:
    """Trap 2.2 across the whole path: the row was drawn for one process; before the person
    answers, that process ends and its number goes to another. The app sends the identity it
    drew, the worker's fresh verdict says ``changed``, nothing is signalled, and the person is
    told once in the menu's problem lines."""
    rig = _Rig(answer=True)
    drawn = rig.left(710)
    rig.table._procs[710] = _proc(1, 60, ("node", "/work/orbit/other.js"), 710, start_us=START + 99_710)  # noqa: SLF001
    assert rig.app._on_capacity_stop((drawn,)) is True, "the app cannot know; it sends what it drew"
    assert rig.submitted == [("capacity_stop", ((710, START + 710),))], rig.submitted
    assert rig.sent == [], rig.sent
    told = [line for line in rig.snap().wiring_errors if line.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]
    assert len(told) == 1 and "node server.js" in told[0] and "another process" in told[0], rig.snap().wiring_errors


def test_a_tree_that_gained_a_live_session_is_neither_stopped_nor_force_stopped() -> None:
    """The review's blocking case, across the whole path. A Force stop ends every process in
    the tree, so a tree with something in use under it must never be signalled. Here the row
    was drawn for a clean tree; before the click a ``claude -p`` worker starts under it. The
    fresh verdict refuses, nothing is signalled, and the person is told once. The same after a
    Stop went out: a terminal appears under the tree, and the Force stop is refused."""
    claude = "/opt/claude/versions/9.9.9"
    rig = _Rig(answer=True)
    drawn = rig.left(700)
    rig.table._procs[704] = _proc(701, 500, ("claude", "-p"), 704, path=claude, comm="9.9.9")  # noqa: SLF001
    assert rig.app._on_capacity_stop((drawn,)) is True
    assert rig.sent == [], rig.sent
    told = [line for line in rig.snap().wiring_errors if line.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]
    assert len(told) == 1 and "still in use" in told[0], rig.snap().wiring_errors
    assert rig.left(700) is None, "the next pass still lists a tree with a live session under it"

    rig = _Rig(answer=True)
    rig.app._on_capacity_stop((rig.left(700),))
    assert rig.sent == [(700, TERM)]
    del rig.sent[:]
    rig.advance(6.0)
    rig.worker._run_capacity_job(force=True)
    still = rig.left(700)
    assert still is not None and still.stop_state == "still_running", still
    rig.table._procs[705] = _proc(703, 2, ("/bin/zsh",), 705, path="/bin/zsh", tdev=0x10000003)  # noqa: SLF001
    assert rig.app._on_capacity_force_stop(still) is True
    assert rig.sent == [], f"a force stop reached a tree with a terminal under it: {rig.sent}"
    assert rig.submitted[-1] == ("capacity_force_stop", (700, START + 700)), rig.submitted


def test_stop_all_sends_only_what_is_proven_and_one_sheet_names_them() -> None:
    """"Stop all" is for proven leftovers only (SPEC 4.10): handed a proven pair and a big one,
    the app asks once, names both proven labels, and the worker signals those two roots."""
    rig = _Rig(answer=True)
    proven_a = capacity.Leftover(pid=700, start_us=START + 700, label="node vitest", klass="proven",
                                 evidence="left by orbit-7c, which ended 14:02", footprint=1300 * MIB, procs=4)
    proven_b = capacity.Leftover(pid=710, start_us=START + 710, label="node server.js", klass="proven",
                                 evidence="left by orbit-7c, which ended 14:02", footprint=60 * MIB, procs=1)
    big = capacity.Leftover(pid=760, start_us=START + 760, label="node repl.js", klass="big", evidence="origin unknown",
                            footprint=2 * GIB, procs=1)
    assert rig.app._on_capacity_stop((proven_a, proven_b, big)) is True
    assert rig.submitted == [("capacity_stop", ((700, START + 700), (710, START + 710)))], rig.submitted
    assert sorted(rig.sent) == [(700, TERM), (710, TERM)], rig.sent
    assert len(rig.asked) == 1 and "node vitest" in rig.asked[0][1] and "node server.js" in rig.asked[0][1], rig.asked
    assert "node repl.js" not in rig.asked[0][1], "a big one is stopped row by row, never in Stop all"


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
    import re

    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
        return []
    defined = re.findall(r"^def (test_[A-Za-z0-9_]+)\(", source, flags=re.M)
    have = {name for name, _obj in collected}
    return [name for name in defined if name not in have]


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
