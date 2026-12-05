"""Ending an idle session from the panel (SPEC-CAPACITY 15.6): the command, the worker, the sheet.

What each test holds, and why it matters:

* the ``session_end`` command's payload is exactly one identity, a pair of plain positive
  ints: a pid alone, a bool, a float, a list or several pairs are refused and logged, and
  nothing is read or signalled. Ending is one session at a time (15.9);
* the worker reads the registry and the table again and sends one SIGTERM through its killer
  seam only when the session is still the same idle one; after a sent signal it wakes the
  sessions (the accounts and capacity refresh) so the row goes;
* a refusal or a failure after the person said yes is told once in the menu's problem lines,
  the way a refused Stop is (the same marker, so the next stop replaces it and it expires),
  with the session's name and the refusal's sentence, and no folder; a sent end tells nothing;
* a failed read is told in :mod:`session_end`'s own sentence, never a copy in the app (review
  C4), and the worker's real reads treat a fleet pass that raises as that failure, never as an
  empty registry refused with a false reason, without matching a note's wording (review C9);
* the AppKit handler asks first with the sheet built from the row alone, sends exactly that
  row's identity on yes and nothing on no, and asks nothing for a row that may not be ended;
* the theme's action waits for the menu to close before it asks.

Nothing here signals anything: the killer is a recorder, the reads are literals, and
``submit`` is a recorder where the handler is tested.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_session_end_ui.py
"""

from __future__ import annotations

import os
import re
import signal
import sys
import time
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import control, fleet, themes  # noqa: E402
from cc_usage_widget.capacity import SessionLoad  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

UID = os.getuid()
MIB = 1024**2
PID = 4243
START_S = float(int(time.time()) - 7200)
START_US = int(START_S * 1_000_000) + 437_219
"""The process table's start has microseconds, the registry's ``procStart`` whole seconds
(15.1): an identity rebuilt from the registry would never match this one (review S2)."""
CANARY = "SESSION_END_UI_CANARY_2M5_do_not_leak"


def _row(**over: Any) -> fleet.SessionRow:
    base: dict[str, Any] = dict(
        pid=PID, cwd=f"/clients/{CANARY}/orbit", name="orbit-7c", status="idle", status_since=time.time() - 1200,
        entrypoint="cli", proc_start=START_S, session_id="0f0e0d0c-1111-4000-8000-000000004243",
    )
    base.update(over)
    return fleet.SessionRow(**base)


def _table() -> StaticTable:
    return StaticTable({PID: dict(ppid=900, uid=UID, ruid=UID, start_us=START_US, footprint=600 * MIB)})


class _Killer:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def __call__(self, pid: int, sig: int) -> None:
        self.calls.append((pid, sig))


def _worker(rows: Any, shown: Any = None) -> tuple[Any, _Killer, list[Any], list[Any]]:
    """A worker whose published sessions are *shown* (what the person saw; default *rows*),
    whose fresh session reads are *rows* and a literal table, whose killer records, and whose
    wake is recorded instead of run. Returns (worker, killer, reads, wakes)."""
    published: list[Any] = []
    seen = tuple(shown if shown is not None else (rows or ()))
    # Drawn with Capacity on, so each line's start is the process table's (review S2).
    # The worker rebuilds the room on each publish from its own Capacity reading, so that
    # reading is current too.
    loads = tuple(SessionLoad(pid=row.pid, start_us=START_US, name=row.name, footprint=600 * MIB) for row in seen)
    at = time.time()
    reading = SimpleNamespace(
        ok=True, stale=False, sampled_at=at, machine=SimpleNamespace(pressure="normal", wall_used=None,
                                                                     wall_limit=None),
        headroom=4, state="calm", pressure_recent="", sessions=loads, leftovers=(), tools=(), other_apps=(),
        system_big=(),
    )
    room = control.ControlRoom(built_at=at, sessions=control.join_sessions(
        seen, reading, None, account_of=lambda _s: "", now=at))
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), sessions=seen,
                                    control=room, capacity=reading),
        sources=(),
    )
    worker._capacity_read_at = at
    killer = _Killer()
    reads: list[Any] = []
    wakes: list[Any] = []

    def reader() -> tuple[Any, Any]:
        reads.append(1)
        return rows, _table()

    worker._session_end_killer = killer
    worker._session_end_reader = reader
    worker._handle_external_wake = lambda scopes: wakes.append(tuple(scopes))  # type: ignore[method-assign]
    return worker, killer, reads, wakes


def _capture_log() -> tuple[list[str], Any]:
    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    return lines, saved


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def test_the_payload_is_exactly_one_identity_of_plain_positive_ints() -> None:
    assert app_mod._CMD_SESSION_END == "session_end"
    assert app_mod._session_end_identity((PID, START_US)) == (PID, START_US)
    for bad in (PID, (PID,), (PID, START_US, 1), [PID, START_US], (True, START_US), (PID, float(START_US)),
                (str(PID), START_US), (0, START_US), (PID, 0), (-2, START_US), ((PID, START_US),),
                ((PID, START_US), (PID + 1, START_US)), None):
        assert app_mod._session_end_identity(bad) is None, bad


def test_a_malformed_command_reads_nothing_and_signals_nothing() -> None:
    worker, killer, reads, wakes = _worker((_row(),))
    lines, saved = _capture_log()
    try:
        worker._handle_command((app_mod._CMD_SESSION_END, [PID, START_US]))
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert (killer.calls, reads, wakes) == ([], [], []), (killer.calls, reads, wakes)
    assert any("ignored a malformed session_end" in line for line in lines), lines


def test_the_worker_ends_on_a_fresh_reading_and_wakes_the_sessions() -> None:
    worker, killer, reads, wakes = _worker((_row(),))
    lines, saved = _capture_log()
    try:
        worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert reads == [1], "the registry and the table are read at the moment of the end"
    assert killer.calls == [(PID, int(signal.SIGTERM))], killer.calls
    assert wakes == [("accounts", "capacity")], wakes
    assert "session end: sent" in lines, lines
    assert not any(line.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER) for line in worker._snapshot.wiring_errors)


def test_a_refusal_after_yes_is_told_once_in_the_menu_with_no_folder() -> None:
    """The session started working between the click and the end: nothing is sent, the menu
    says so once with the session's name, and a second refusal replaces the first line."""
    busy = _row(status="busy", status_since=time.time() - 20)
    worker, killer, _reads, wakes = _worker((busy,), shown=(_row(),))
    lines, saved = _capture_log()
    try:
        worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
        worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert killer.calls == [] and wakes == [], (killer.calls, wakes)
    told = [text for text in worker._snapshot.wiring_errors if text.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]
    assert told == ["Could not stop the session orbit-7c: It is no longer idle for 15 minutes or more, "
                    "so nothing was sent."], told
    assert CANARY not in "\n".join(told + lines) and "/clients/" not in "\n".join(told + lines)
    assert lines.count("session end: refused (not_idle)") == 2, lines


def test_a_read_that_fails_is_a_failure_told_once_and_sends_nothing() -> None:
    worker, killer, _reads, wakes = _worker(None)  # the registry could not be read
    worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    told = [text for text in worker._snapshot.wiring_errors if text.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]
    assert killer.calls == [] and wakes == [] and len(told) == 1, (killer.calls, told)
    assert "could not read the sessions again" in told[0], told

    def raising() -> tuple[Any, Any]:
        raise OSError(CANARY)

    worker._session_end_reader = raising
    lines, saved = _capture_log()
    try:
        worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert killer.calls == [] and CANARY not in "\n".join(lines + list(worker._snapshot.wiring_errors))


def test_a_failed_read_tells_session_ends_own_sentence() -> None:
    """When the worker's own reads raise, the sentence the menu shows is the one
    :mod:`session_end` returns for a reading it could not make, taken from the module, never
    retyped in the app (review C4): a copy would drift the day the module's wording changes,
    and the person would read two different reasons for the same failure."""
    from cc_usage_widget import session_end

    saved = session_end._MSG_NOT_CHECKED
    session_end._MSG_NOT_CHECKED = "CANARY sentence C4: nothing was sent."
    try:
        assert session_end.end(PID, START_US, sessions=None, table=None, killer=_Killer()).message \
            == "CANARY sentence C4: nothing was sent.", "end() and not_checked() share one sentence"
        worker, killer, _reads, _wakes = _worker((_row(),))

        def raising() -> tuple[Any, Any]:
            raise OSError("registry gone")

        worker._session_end_reader = raising
        worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    finally:
        session_end._MSG_NOT_CHECKED = saved
    told = [text for text in worker._snapshot.wiring_errors if text.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]
    assert killer.calls == [] and told == ["Could not stop the session orbit-7c: CANARY sentence C4: nothing was sent."], told


@contextmanager
def _real_reads(collect: Any, table: Any) -> Iterator[None]:
    """Run the worker's own :meth:`_session_end_reads` with ``fleet.collect`` and
    ``procs.default_table`` replaced by stand-ins: no registry or process of this Mac is read."""
    from cc_usage_widget import procs

    saved = (fleet.collect, procs.default_table)
    fleet.collect = collect  # type: ignore[assignment]
    procs.default_table = lambda: table  # type: ignore[assignment]
    try:
        yield
    finally:
        fleet.collect, procs.default_table = saved  # type: ignore[assignment]


def test_the_real_reads_take_the_fleets_rows_and_an_unreadable_fleet_is_a_failure() -> None:
    """The worker's own reads, not a stand-in reader (review C9). A fleet pass that reads gives
    its rows to end(), which sends the one signal. A fleet pass that raises is a failure told
    as "could not read the sessions again": it must never become an empty registry, which
    end() would refuse as "not a session", a false reason for a session that is still there.
    The unreadable case is known from the raise itself, not from the wording of a note."""
    asked: list[dict[str, Any]] = []
    idle = _row()

    def collect(**kwargs: Any) -> fleet.FleetSnapshot:
        asked.append(kwargs)
        return fleet.FleetSnapshot(sessions=(idle,))

    worker, killer, _reads, wakes = _worker((idle,))
    worker._session_end_reader = None
    accounts = (SimpleNamespace(slot=2, vendor=app_mod.VENDOR_CLAUDE, email="pat@example.com"),
                SimpleNamespace(slot=3, vendor=app_mod.VENDOR_CLAUDE, email=""))
    worker._snapshot = replace(worker._snapshot, accounts=accounts, active=accounts[0])
    with _real_reads(collect, _table()):
        rows, table = worker._session_end_reads()
        assert rows == (idle,) and isinstance(table, StaticTable), (rows, table)
        # the same pass the panel's own fleet read makes, with the same arguments
        worker._collect_fleet(accounts, accounts[0])
        assert asked[0] == asked[1] and asked[0]["active_slot"] == 2 and asked[0]["emails"] == {2: "pat@example.com"}, asked
        worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    assert killer.calls == [(PID, int(signal.SIGTERM))] and wakes == [("accounts", "capacity")], (killer.calls, wakes)

    def broken(**_kwargs: Any) -> fleet.FleetSnapshot:
        raise OSError(CANARY)

    worker, killer, _reads, wakes = _worker((_row(),))
    worker._session_end_reader = None
    lines, saved = _capture_log()
    try:
        with _real_reads(broken, _table()):
            worker._handle_command((app_mod._CMD_SESSION_END, (PID, START_US)))
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    told = [text for text in worker._snapshot.wiring_errors if text.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]
    assert killer.calls == [] and wakes == [], (killer.calls, wakes)
    assert told == ["Could not stop the session orbit-7c: "
                    "The panel could not read the sessions again, so nothing was sent."], told
    assert "session end: refused (not_a_session)" not in lines, lines
    assert CANARY not in "\n".join(lines + told), lines


# ---------------------------------------------------------------------------
# the AppKit handler and the theme's action
# ---------------------------------------------------------------------------


@contextmanager
def _app(answer: bool) -> Iterator[tuple[Any, list[tuple[Any, Any]], list[tuple[str, str, str]]]]:
    asked: list[tuple[str, str, str]] = []
    submitted: list[tuple[Any, Any]] = []

    def confirm(title: str, message: str, ok: str = "OK") -> bool:
        asked.append((title, message, ok))
        return answer

    app = app_mod.CCUsageWidgetApp(confirm=confirm)
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    app._after_menu = lambda fn: fn()  # type: ignore[method-assign]
    try:
        yield app, submitted, asked
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


def _endable() -> control.SessionLine:
    """The row as the panel draws it with Capacity on: its start is the process table's."""
    load = SessionLoad(pid=PID, start_us=START_US, name="orbit-7c", footprint=600 * MIB)
    reading = SimpleNamespace(ok=True, sessions=(load,))
    line = control.join_sessions((_row(),), reading, None, account_of=lambda _s: "", now=time.time())[0]
    assert line.can_end and line.start_us == START_US, line
    return line


def test_yes_sends_exactly_the_rows_identity_and_no_sends_nothing() -> None:
    line = _endable()
    with _app(True) as (app, submitted, asked):
        assert app._on_session_end(line) is True
    assert submitted == [("session_end", (PID, START_US))], submitted
    title, message, ok = asked[0]
    assert (title, ok) == ("End orbit-7c?", "End session"), asked
    assert "600 MB" in message and "claude --resume" in message and CANARY not in message, message
    with _app(False) as (app, submitted, asked):
        assert app._on_session_end(line) is False
    assert submitted == [] and len(asked) == 1, (submitted, asked)


def test_a_row_that_may_not_be_ended_asks_nothing() -> None:
    line = _endable()
    for bad in (replace(line, can_end=False, end_note="working"), replace(line, start_us=0), None):
        with _app(True) as (app, submitted, asked):
            assert app._on_session_end(bad) is False
        assert (submitted, asked) == ([], []), bad


def test_the_sheet_says_how_long_from_the_published_room() -> None:
    line = _endable()
    room = control.ControlRoom(built_at=float(line.state_since or 0) + 3 * 3600, sessions=(line,))
    with _app(False) as (app, _submitted, asked):
        app._snapshot = replace(app._snapshot, control=room)
        app._on_session_end(line)
    assert "idle for 3 hours" in asked[0][1], asked
    assert themes.session_end_sheet(line, at=room.built_at) == asked[0], "one spelling of the sheet"


def test_the_theme_action_waits_for_the_menu_to_close() -> None:
    asked: list[Any] = []
    app = app_mod.CCUsageWidgetApp(confirm=lambda *a: asked.append(a) or False)
    try:
        assert themes.ThemeActions().session_end(_endable()) is None, "the default action does nothing"
        app._theme_actions(app.snapshot()).session_end(_endable())
        assert asked == [], asked
        pending = getattr(app, "_after_menu_pending", [])
        assert len(pending) == 1, pending
        for timer in list(pending):
            timer.callback(timer)
        assert [a[0] for a in asked] == ["End orbit-7c?"], asked
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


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
