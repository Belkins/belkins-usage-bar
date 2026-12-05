"""The control room's wave-3 additions (SPEC-CAPACITY 15.6, 15.7): which rows may be ended,
the memory wall in the answer, and the savers.

What each test holds, and why it matters:

* every session row says whether it may be ended and, when not, why in plain words. Only an
  idle row, idle for 900 s or more, not a helper, with its identity known (pid, the
  registry's own start, and a start read from the process table for the same pid) is
  offered: an offer on a working or waiting row would invite ending someone's live work, one
  on a row whose start is unknown could reach a process that inherited the pid, and one whose
  start was rebuilt from the registry's whole seconds is an action that cannot succeed, since
  end() compares it with the table's microseconds and refuses it as another process
  (review S2);
* the machine half of "can I start another" says no at 0.90 of the compressed-memory wall and
  tight from 0.80, on both sides of each line, each with its sentence and its place in the
  log line: macOS ended 4,259 processes when that store ran out (15.1), and no headroom figure
  sees it coming. Unread counters change nothing: an unknown share is never evidence;
* savers come largest first with their actions; a figure that was not read is left out and
  never drawn as zero; an app is a saver from 4 GiB; resident sizes (another user's processes)
  are not footprints; a stale reading lends no saver.

The memory lane adds ``Machine.wall_used``, ``Machine.wall_limit`` and
``CapacitySnapshot.system_big`` in its own tree; here they are read from stand-in objects.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_control_wave3.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import control, fleet, session_end  # noqa: E402
from cc_usage_widget.capacity import Leftover, SessionLoad, ToolGroup  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
NOW = 1_796_100_000.0
START_S = 1_796_000_000.0
SETTINGS = {"capacity_enabled": True, "capacity_interval_seconds": 10}
ROOMY = control.QuotaGate(default_alias="main", default_has_room=True, rooms=(2, 2), window="5h", pct=42.0)


def _row(pid: int, **over: Any) -> fleet.SessionRow:
    base: dict[str, Any] = dict(
        pid=pid, cwd=f"/work/orbit-{pid}", name=f"orbit-{pid}", status="idle", status_since=NOW - 1000,
        entrypoint="cli", proc_start=START_S + pid, session_id=f"{pid:08x}-aaaa-4000-8000-{pid:012x}",
    )
    base.update(over)
    return fleet.SessionRow(**base)


FINE_US = 437_219
"""The process table's start carries microseconds; the registry's ``procStart`` is whole
seconds (15.1). A fixture on a whole second would hide review S2."""


def _load(row: fleet.SessionRow, footprint: int) -> SessionLoad:
    start = int((row.proc_start or 0) * 1_000_000)
    return SessionLoad(pid=row.pid, start_us=start + FINE_US if start else 0, name=row.name, footprint=footprint)


def _machine(used: Any = None, limit: Any = None, **over: Any) -> SimpleNamespace:
    """A stand-in Machine with the memory lane's two counters."""
    base: dict[str, Any] = dict(pressure="normal", wall_used=used, wall_limit=limit)
    base.update(over)
    return SimpleNamespace(**base)


def _reading(**over: Any) -> SimpleNamespace:
    """A current Capacity reading, as a stand-in so it can carry ``system_big``."""
    base: dict[str, Any] = dict(
        ok=True, stale=False, sampled_at=NOW, machine=_machine(), headroom=4, state="calm",
        pressure_recent="", sessions=(), leftovers=(), tools=(), other_apps=(), system_big=(),
    )
    base.update(over)
    return SimpleNamespace(**base)


def _line(row: fleet.SessionRow) -> control.SessionLine:
    """The row joined with a current Capacity reading of its own process, as the panel draws it."""
    reading = _reading(sessions=(_load(row, 600 * MIB),))
    return control.join_sessions((row,), reading, None, account_of=lambda _s: "", now=NOW)[0]


# ---------------------------------------------------------------------------
# can_end and end_note (15.6)
# ---------------------------------------------------------------------------


def test_every_state_and_every_reason_for_no_has_its_note() -> None:
    """The note is what the person reads instead of an End button: each in plain words."""
    cases = {
        "working": (_row(1, status="busy", status_since=NOW - 30), "working"),
        "background": (_row(2, status="busy", status_since=NOW - 4000), "a background task runs"),
        "waiting": (_row(3, status="waiting"), "waiting for you"),
        "limit": (_row(4, hit_rate_limit=True, limit_since=NOW - 2000), "at a limit"),
        "credits": (_row(5, latched_credits=True), "out of credits"),
        "young": (_row(6, status_since=NOW - 600), "idle for under 15 minutes"),
        "shell": (_row(7, status="shell"), "a shell runs"),
        "no word": (_row(8, status=""), "not read"),
        "unknown word": (_row(9, status="compacting"), "not read"),
        "no stamp": (_row(10, status_since=None), "not read"),
        "no start": (_row(11, proc_start=None), "not read"),
        "helper": (_row(12, entrypoint="sdk-cli"), "a helper session"),
    }
    for why, (row, note) in cases.items():
        line = _line(row)
        assert (line.can_end, line.end_note) == (False, note), (why, line.can_end, line.end_note)
    ok = _line(_row(13))
    assert (ok.can_end, ok.end_note) == (True, ""), ok


def test_an_end_is_offered_from_900_seconds_of_idle_and_not_before() -> None:
    young = _line(_row(1, status_since=NOW - 899))
    old = _line(_row(1, status_since=NOW - 900))
    assert (young.can_end, young.end_note) == (False, "idle for under 15 minutes"), young
    assert (old.can_end, old.end_note) == (True, ""), old


def test_a_row_whose_process_start_disagrees_lends_no_start_and_no_offer() -> None:
    """A Capacity reading for the same pid whose start is 3 s off is another process: it
    lends the row no memory and no start. The row keeps the registry's start for drawing,
    but that start is whole seconds and the table's has microseconds, so end() would refuse
    it as another process: no End is offered, and the note says the process was not read
    (review S2; before the fix the offer stood)."""
    row = _row(1)
    stranger = SessionLoad(pid=1, start_us=int((START_S + 1 + 3.0) * 1_000_000), name="x", footprint=900 * MIB)
    line = control.join_sessions((row,), _reading(sessions=(stranger,)), None, account_of=lambda _s: "",
                                 now=NOW)[0]
    assert line.footprint is None and line.start_us == int((START_S + 1) * 1_000_000), line
    assert (line.can_end, line.end_note) == (False, "its process not read"), line


def test_with_no_capacity_reading_an_idle_row_offers_no_end_it_could_not_finish() -> None:
    """Capacity off, or its sample old or failed: nothing read this pid's start from the
    process table, so the only start is the registry's whole second. end() compares the
    identity exactly with the table's microseconds, and such an End is refused, always,
    with the false sentence "That process number now belongs to another process". So the
    row says its process was not read and offers nothing (review S2)."""
    row = _row(4101)
    for reading in (None, _reading(ok=False, sessions=(_load(row, 600 * MIB),))):
        line = control.join_sessions((row,), reading, None, account_of=lambda _s: "", now=NOW)[0]
        assert (line.can_end, line.end_note) == (False, "its process not read"), (reading, line)
    room = control.build((row,), None, None, ROOMY, account_of=lambda _s: "", now=NOW,
                         settings={**SETTINGS, "capacity_enabled": False})
    assert (room.sessions[0].can_end, room.sessions[0].end_note) == (False, "its process not read"), room.sessions
    assert not any(saver.key == "idle_sessions" for saver in room.savers), "no saver offers an end that cannot run"
    # Why: the start rebuilt from the registry is refused by end() against the table's.
    table = StaticTable({4101: dict(ppid=900, uid=os.getuid(), ruid=os.getuid(),
                                 start_us=int((START_S + 4101) * 1_000_000) + FINE_US)})
    rebuilt = session_end.end(4101, line.start_us, sessions=(row,), table=table, killer=lambda _p, _s: None, now=NOW)
    assert (rebuilt.outcome, rebuilt.refusal) == ("refused", "changed"), rebuilt


def test_a_start_read_from_the_table_is_offered_and_end_takes_it_as_the_same_process() -> None:
    """The other side: with this pid's process read (a matched Capacity load), the row offers
    the End with the table's own start, to the microsecond, and end() given that identity
    finds the same idle session and sends its one signal."""
    row = _row(4101)
    line = _line(row)
    fine = int((START_S + 4101) * 1_000_000) + 437_219
    assert (line.can_end, line.end_note, line.start_us) == (True, "", fine), line
    table = StaticTable({4101: dict(ppid=900, uid=os.getuid(), ruid=os.getuid(), start_us=fine)})
    sent: list[tuple[int, int]] = []
    result = session_end.end(line.pid, line.start_us, sessions=(row,), table=table,
                             killer=lambda pid, sig: sent.append((pid, sig)), now=NOW)
    assert (result.outcome, len(sent)) == ("sent", 1), (result, sent)


def test_end_check_wants_the_tables_start_within_2_seconds_of_the_registrys() -> None:
    """end_check on its own: a start more than 2 s from procStart is another process, and no
    start at all is a process not read; 1.9 s off is the same process (the registry's ctime
    string is whole seconds, local time)."""
    def check(start_us: Any) -> tuple[bool, str]:
        return control.end_check("idle", NOW - 1000, now=NOW, helper=False, pid=7, start_us=start_us,
                                 proc_start=START_S)

    assert check(int((START_S + 1.9) * 1_000_000)) == (True, "")
    assert check(int((START_S - 1.9) * 1_000_000)) == (True, "")
    for bad in (int((START_S + 2.1) * 1_000_000), int((START_S - 2.1) * 1_000_000), 0, None, -5):
        assert check(bad) == (False, "its process not read"), bad


def test_a_start_lent_by_capacity_alone_is_no_identity_for_an_end() -> None:
    """With no ``procStart`` in the registry the join takes Capacity's process for the same
    pid, start and all (13.3). That start says which process holds the pid now, not that it
    is the session the record was written for: a pid recycled since would be a stranger. So
    the row draws its memory and offers no end."""
    row = _row(1, proc_start=None)
    load = SessionLoad(pid=1, start_us=int((START_S + 1) * 1_000_000), name="x", footprint=900 * MIB)
    line = control.join_sessions((row,), _reading(sessions=(load,)), None, account_of=lambda _s: "", now=NOW)[0]
    assert line.footprint == 900 * MIB and line.start_us > 0, line
    assert (line.can_end, line.end_note) == (False, "not read"), line


def test_the_json_for_agents_says_which_rows_can_end() -> None:
    rows = (_row(1), _row(2, status="busy", status_since=NOW - 30))
    room = control.build(rows, _reading(sessions=tuple(_load(row, 600 * MIB) for row in rows)), None, ROOMY,
                         account_of=lambda _s: "", now=NOW, settings=SETTINGS, capacity_read_at=NOW)
    by_name = {item["name"]: item for item in control.to_json(room)["sessions"]}
    assert (by_name["orbit-1"]["can_end"], by_name["orbit-2"]["can_end"]) == (True, False), by_name


# ---------------------------------------------------------------------------
# the wall (15.7)
# ---------------------------------------------------------------------------


def _start(machine: Any, headroom: Any = 4) -> control.StartAnother:
    return control.start_another(_reading(machine=machine, headroom=headroom), ROOMY, now=NOW, settings=SETTINGS,
                                 read_at=NOW)


def test_the_wall_says_no_from_090_and_tight_from_080_on_both_sides() -> None:
    limit = 1_000_000
    below = _start(_machine(799_999, limit))
    near = _start(_machine(800_000, limit))
    nearly = _start(_machine(899_999, limit))
    at = _start(_machine(900_000, limit))
    assert (below.machine, below.reasons) == ("yes", ()), below
    assert (near.machine, near.reasons) == ("tight", ("wall_near",)), near
    assert (nearly.machine, nearly.reasons) == ("tight", ("wall_near",)), nearly
    assert (at.verdict, at.machine, at.reasons) == ("no", "no", ("memory_wall",)), at
    assert near.sentence == "Start another: tight, room for 4 but compressed memory is at 80% of what macOS allows"
    assert nearly.sentence.endswith("at 89% of what macOS allows"), "89.9% is not called 90%"
    assert at.sentence == ("Start another: no, compressed memory is at 90% of what macOS allows, "
                           "and macOS ends processes at the limit"), at.sentence
    assert at.number == 4, "the number is still the machine's headroom"
    assert control.sentence_tone(at) == "crit" and control.sentence_tone(near) == "warn"


def test_the_wall_binds_where_the_headroom_cannot() -> None:
    """At the wall the answer is no even with no headroom figure; near it, a headroom of 0
    is the binding no; with the accounts unread, the machine half still says what it found."""
    assert _start(_machine(950, 1000), headroom=None).reasons == ("memory_wall",)
    assert _start(_machine(850, 1000), headroom=0).reasons == ("no_headroom",)
    unread = control.start_another(_reading(machine=_machine(850, 1000)), None, now=NOW, settings=SETTINGS,
                                   read_at=NOW)
    assert unread.verdict == "unknown" and unread.machine == "tight", unread
    assert "compressed memory is at 85% of what macOS allows" in unread.sentence, unread.sentence


def test_a_critical_state_the_wall_caused_names_the_wall_and_one_it_did_not_keeps_its_own() -> None:
    """From 0.90 the memory lane makes the Capacity state critical too. The answer must still
    say why in the words a person can act on ("compressed memory is at 93% of what macOS
    allows"), not "memory is critical"; a critical state with the wall low came from the
    kernel's pressure and keeps memory_critical. Written at the join of the two lanes."""
    walled = control.start_another(_reading(machine=_machine(935, 1000), state="critical"), ROOMY, now=NOW,
                                   settings=SETTINGS, read_at=NOW)
    assert (walled.machine, walled.reasons[:1]) == ("no", ("memory_wall",)), walled
    pressed = control.start_another(_reading(machine=_machine(400, 1000, pressure="critical"), state="critical"),
                                    ROOMY, now=NOW, settings=SETTINGS, read_at=NOW)
    assert (pressed.machine, pressed.reasons[:1]) == ("no", ("memory_critical",)), pressed
    # The lines are capacity's own, so the answer and the state cross them together.
    assert (control._WALL_NEAR, control._WALL_AT) == (0.80, 0.90)


def test_unread_counters_change_nothing() -> None:
    for machine in (
        SimpleNamespace(pressure="normal"),
        _machine(None, 1000),
        _machine(950, None),
        _machine(950, 0),
        _machine(True, 1),  # a bool is no counter: read as 1 of 1 it would say the wall is reached
        _machine(950, True),
        _machine(-5, 1000),
        _machine("950", "1000"),
    ):
        start = _start(machine)
        assert (start.machine, start.reasons) == ("yes", ()), (machine, start)


def test_the_log_line_names_the_wall() -> None:
    for used, reason in ((900, "memory_wall"), (800, "wall_near")):
        room = control.build((), _reading(machine=_machine(used, 1000)), None, ROOMY, account_of=lambda _s: "",
                             now=NOW, settings=SETTINGS, capacity_read_at=NOW)
        assert f"({reason})" in control.log_line(room), control.log_line(room)


# ---------------------------------------------------------------------------
# savers (15.7)
# ---------------------------------------------------------------------------


def _room(rows: Any, reading: Any, read_at: Any = NOW) -> control.ControlRoom:
    return control.build(rows, reading, None, ROOMY, account_of=lambda _s: "", now=NOW, settings=SETTINGS,
                         capacity_read_at=read_at)


def _left(pid: int, footprint: int) -> Leftover:
    return Leftover(pid=pid, start_us=1_000 + pid, label="node vitest", klass="proven", evidence="x",
                    footprint=footprint)


def test_savers_come_largest_first_with_their_actions_and_words() -> None:
    idle1, idle2, busy = _row(1), _row(2), _row(3, status="busy", status_since=NOW - 30)
    helper = _row(4, entrypoint="sdk-cli")
    reading = _reading(
        sessions=(_load(idle1, 700 * MIB), _load(idle2, 500 * MIB), _load(busy, 3 * GIB), _load(helper, 150 * MIB)),
        leftovers=(_left(70, 300 * MIB), _left(71, 200 * MIB)),
        tools=(ToolGroup(key="antigravity", label="Antigravity", footprint=6 * GIB),),
        other_apps=(ToolGroup(key="app:Orbit Browser", label="Orbit Browser", kind="app", footprint=5 * GIB),),
        system_big=(SimpleNamespace(name="WindowServer", footprint=2 * GIB, compressed=GIB),),
    )
    room = _room((idle1, idle2, busy, helper), reading)
    got = [(s.key, s.title, s.figure, s.bytes, s.action) for s in room.savers]
    assert got == [
        ("app:antigravity", "Antigravity", "6.0 GB", 6 * GIB, ""),
        ("app:Orbit Browser", "Orbit Browser", "5.0 GB", 5 * GIB, ""),
        ("system:WindowServer", "WindowServer", "2.0 GB", 2 * GIB, ""),
        ("idle_sessions", "2 idle sessions", "1.2 GB", 1200 * MIB, "sessions"),
        ("leftovers", "2 processes left behind", "500 MB", 500 * MIB, "stop_all"),
        ("helpers", "1 helper session", "150 MB", 150 * MIB, ""),
    ], got
    assert control.to_json(room)["savers"][3] == {
        "key": "idle_sessions", "title": "2 idle sessions", "bytes": 1200 * MIB, "action": "sessions"}


def test_an_app_is_a_saver_from_4_gib_and_a_resident_size_never() -> None:
    reading = _reading(other_apps=(
        ToolGroup(key="app:Under", label="Under", kind="app", footprint=4 * GIB - 1),
        ToolGroup(key="app:At", label="At", kind="app", footprint=4 * GIB),
        ToolGroup(key="app:orbitd", label="orbitd", kind="resident", resident=9 * GIB, footprint=9 * GIB),
    ))
    keys = [saver.key for saver in _room((), reading).savers]
    assert keys == ["app:At"], keys


def test_a_savers_jitter_rebuilds_nothing_and_a_real_move_does() -> None:
    """A leftover's raw footprint moves a few megabytes on most passes. The worker swaps in a
    new room only when :func:`control.display_key` changes, so a key that read the raw figure
    would rebuild the menu on every pass for a change nobody can see (13.11)."""
    keys = [control.display_key(_room((), _reading(leftovers=(_left(70, size),))))
            for size in (520 * MIB, 525 * MIB, 900 * MIB)]
    assert keys[0] == keys[1], "5 MB of jitter is no change"
    assert keys[0] != keys[2], "a 380 MB move is"


def test_a_figure_that_was_not_read_is_left_out_never_zero() -> None:
    """An idle row that may be ended but whose memory was not read keeps its action and no
    figure (a room made by hand: from the join, an endable row has its process read); a
    helper total or a system row that was not read is no saver; a stale reading lends no
    saver at all, and an idle row whose process it did not read offers no end (review S2)."""
    idle = _row(1)
    helper = _row(4, entrypoint="sdk-cli")
    reading = _reading(
        leftovers=(_left(70, 300 * MIB),),
        system_big=(SimpleNamespace(name="kernel_task", footprint=None, compressed=None),),
    )
    room = _room((idle, helper), reading)
    got = {s.key: (s.figure, s.bytes, s.action) for s in room.savers}
    assert got == {"leftovers": ("300 MB", 300 * MIB, "stop_all")}, got
    unread = control.SessionLine(pid=1, start_us=1, can_end=True, footprint=None)
    read = control.SessionLine(pid=2, start_us=2, can_end=True, footprint=400 * MIB)
    alone = control.build_savers((unread,), (), None, reading)
    assert [(s.key, s.figure, s.bytes, s.action) for s in alone][-1] == ("idle_sessions", "", None, "sessions"), alone
    assert alone[-1].key == "idle_sessions", "an unread figure sorts last, never as zero"
    partial = control.build_savers((unread, read), (), None, None)
    assert [(s.key, s.figure, s.bytes) for s in partial] == [("idle_sessions", "at least 400 MB", 400 * MIB)]
    stale = control.build((idle,), _reading(sampled_at=NOW - 3600, leftovers=(_left(70, 300 * MIB),),
                                            sessions=(_load(idle, 600 * MIB),)), None, ROOMY,
                          account_of=lambda _s: "", now=NOW, settings=SETTINGS, capacity_read_at=NOW - 3600)
    assert [s.key for s in stale.savers] == [], stale.savers
    assert all("0 MB" != s.figure for s in room.savers + alone + partial + stale.savers)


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
