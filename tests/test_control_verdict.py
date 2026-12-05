""""Can I start another session": the verdict of ``SPEC-CAPACITY.md`` section 13.4.

The number is the machine's headroom; quota is a gate on it, never a count added across
accounts. What each test defends:

===  ===================================================================  ===============================================================
 1   every machine row crossed with every quota row: verdict, reasons     :func:`test_every_machine_row_crossed_with_every_quota_row`
     and the sentence, as literals
 2   4 December, 18:07: +3 and calm under pressure warning is tight       :func:`test_the_reading_of_4_december_at_18_07_is_tight_never_yes`
 3   the share of swap in use says nothing and is not read                :func:`test_the_share_of_swap_in_use_changes_nothing`
 4   a reading older than three intervals is not current                  :func:`test_a_reading_older_than_three_intervals_is_not_current`
 5   "Capacity is off" only when the setting is off; on and not yet read   :func:`test_capacity_off_is_the_setting_and_no_reading_yet_is_not_read`
     is "machine not read"; unknown is never yes
===  ===================================================================  ===============================================================

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_control_verdict.py
"""

from __future__ import annotations

import itertools
import os
import re
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import control  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine  # noqa: E402

GIB = 1024**3
NOW = 1_796_400_000.0
ON = {"capacity_interval_seconds": 10}


def _machine(pressure: str = "normal", **over: Any) -> Machine:
    base: dict[str, Any] = dict(
        ram_total=48 * GIB, wanted=40 * GIB, available=7 * GIB, swap_used=18 * GIB, swap_total=20 * GIB, pressure=pressure
    )
    base.update(over)
    return Machine(**base)


def _cap(**over: Any) -> CapacitySnapshot:
    base: dict[str, Any] = dict(sampled_at=NOW - 5, machine=_machine(), headroom=4, state="calm")
    base.update(over)
    return CapacitySnapshot(**base)


MACHINE_ROWS: dict[str, tuple[Any, dict[str, Any]]] = {
    "off": (_cap(), {"capacity_enabled": False, "capacity_interval_seconds": 10}),
    "failed": (_cap(ok=False), ON),
    "stale": (_cap(sampled_at=NOW - 31), ON),
    "critical": (_cap(state="critical", headroom=0), ON),
    "swapping": (_cap(state="swapping", headroom=2), ON),
    "no_headroom": (_cap(headroom=0), ON),
    "pressure": (_cap(headroom=3, machine=_machine("warning")), ON),
    "few_left": (_cap(state="few_left", headroom=1), ON),
    "heat": (_cap(state="heat"), ON),
    "cpu": (_cap(state="cpu"), ON),
    "calm": (_cap(), ON),
}

QUOTA_ROWS: dict[str, control.QuotaGate] = {
    "unknown": control.QuotaGate(),
    "full": control.QuotaGate(default_alias="main", default_has_room=False, rooms=(0, 4), next_reset="00:00"),
    "switch": control.QuotaGate(default_alias="main", default_has_room=False, rooms=(2, 4)),
    "yes": control.QuotaGate(default_alias="main", default_has_room=True, rooms=(3, 4), window="5h", pct=42.0),
    "moves": control.QuotaGate(default_alias="main", default_has_room=False, rooms=(2, 4), autoswitch=True),
}

# (machine row, quota row, verdict, number, reasons, sentence): every pair, written out.
EXPECTED = [
    ("off", "unknown", "unknown", None, ("capacity_off", "quota_unknown"), "Start another: unknown, Capacity is off · accounts not read"),
    ("off", "full", "no", None, ("quota_full", "capacity_off"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("off", "switch", "unknown", None, ("capacity_off", "quota_switch"), "Start another: unknown, Capacity is off · 2 of 4 accounts have room"),
    ("off", "yes", "unknown", None, ("capacity_off",), "Start another: unknown, Capacity is off · 3 of 4 accounts have room"),
    ("off", "moves", "unknown", None, ("capacity_off", "quota_switch"), "Start another: unknown, Capacity is off · 2 of 4 accounts have room"),
    ("failed", "unknown", "unknown", None, ("machine_unknown", "quota_unknown"), "Start another: unknown, machine not read · accounts not read"),
    ("failed", "full", "no", None, ("quota_full", "machine_unknown"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("failed", "switch", "unknown", None, ("machine_unknown", "quota_switch"), "Start another: unknown, machine not read · 2 of 4 accounts have room"),
    ("failed", "yes", "unknown", None, ("machine_unknown",), "Start another: unknown, machine not read · 3 of 4 accounts have room"),
    ("failed", "moves", "unknown", None, ("machine_unknown", "quota_switch"), "Start another: unknown, machine not read · 2 of 4 accounts have room"),
    ("stale", "unknown", "unknown", None, ("machine_stale", "quota_unknown"), "Start another: unknown, machine reading is old · accounts not read"),
    ("stale", "full", "no", None, ("quota_full", "machine_stale"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("stale", "switch", "unknown", None, ("machine_stale", "quota_switch"), "Start another: unknown, machine reading is old · 2 of 4 accounts have room"),
    ("stale", "yes", "unknown", None, ("machine_stale",), "Start another: unknown, machine reading is old · 3 of 4 accounts have room"),
    ("stale", "moves", "unknown", None, ("machine_stale", "quota_switch"), "Start another: unknown, machine reading is old · 2 of 4 accounts have room"),
    ("critical", "unknown", "no", 0, ("memory_critical", "quota_unknown"), "Start another: no, memory is critical"),
    ("critical", "full", "no", 0, ("memory_critical", "quota_full"), "Start another: no, memory is critical"),
    ("critical", "switch", "no", 0, ("memory_critical", "quota_switch"), "Start another: no, memory is critical"),
    ("critical", "yes", "no", 0, ("memory_critical",), "Start another: no, memory is critical"),
    ("critical", "moves", "no", 0, ("memory_critical", "quota_switch"), "Start another: no, memory is critical"),
    ("swapping", "unknown", "no", 2, ("swapping", "quota_unknown"), "Start another: no, the Mac is swapping"),
    ("swapping", "full", "no", 2, ("quota_full", "swapping"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("swapping", "switch", "no", 2, ("swapping", "quota_switch"), "Start another: no, the Mac is swapping"),
    ("swapping", "yes", "no", 2, ("swapping",), "Start another: no, the Mac is swapping"),
    ("swapping", "moves", "no", 2, ("swapping", "quota_switch"), "Start another: no, the Mac is swapping"),
    ("no_headroom", "unknown", "no", 0, ("no_headroom", "quota_unknown"), "Start another: no, no free memory for one more"),
    ("no_headroom", "full", "no", 0, ("quota_full", "no_headroom"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("no_headroom", "switch", "no", 0, ("no_headroom", "quota_switch"), "Start another: no, no free memory for one more"),
    ("no_headroom", "yes", "no", 0, ("no_headroom",), "Start another: no, no free memory for one more"),
    ("no_headroom", "moves", "no", 0, ("no_headroom", "quota_switch"), "Start another: no, no free memory for one more"),
    ("pressure", "unknown", "unknown", 3, ("pressure_warning", "quota_unknown"), "Start another: by memory alone, tight, +3 by free memory but memory pressure is high · accounts not read"),
    ("pressure", "full", "no", 3, ("quota_full", "pressure_warning"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("pressure", "switch", "tight", 3, ("pressure_warning", "quota_switch"), "Start another: tight, +3 by free memory but memory pressure is high · main is full, switch first (2 of 4 have room)"),
    ("pressure", "yes", "tight", 3, ("pressure_warning",), "Start another: tight, +3 by free memory but memory pressure is high"),
    ("pressure", "moves", "tight", 3, ("pressure_warning", "quota_switch"), "Start another: tight, +3 by free memory but memory pressure is high"),
    ("few_left", "unknown", "unknown", 1, ("few_left", "quota_unknown"), "Start another: by memory alone, tight, 1 more fits · accounts not read"),
    ("few_left", "full", "no", 1, ("quota_full", "few_left"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("few_left", "switch", "tight", 1, ("few_left", "quota_switch"), "Start another: tight, 1 more fits · main is full, switch first (2 of 4 have room)"),
    ("few_left", "yes", "tight", 1, ("few_left",), "Start another: tight, 1 more fits"),
    ("few_left", "moves", "tight", 1, ("few_left", "quota_switch"), "Start another: tight, 1 more fits"),
    ("heat", "unknown", "unknown", 4, ("heat", "quota_unknown"), "Start another: by memory alone, tight, room for 4 but the Mac is running hot · accounts not read"),
    ("heat", "full", "no", 4, ("quota_full", "heat"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("heat", "switch", "tight", 4, ("heat", "quota_switch"), "Start another: tight, room for 4 but the Mac is running hot · main is full, switch first (2 of 4 have room)"),
    ("heat", "yes", "tight", 4, ("heat",), "Start another: tight, room for 4 but the Mac is running hot"),
    ("heat", "moves", "tight", 4, ("heat", "quota_switch"), "Start another: tight, room for 4 but the Mac is running hot"),
    ("cpu", "unknown", "unknown", 4, ("cpu", "quota_unknown"), "Start another: by memory alone, tight, room for 4 but the CPU is saturated · accounts not read"),
    ("cpu", "full", "no", 4, ("quota_full", "cpu"), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("cpu", "switch", "tight", 4, ("cpu", "quota_switch"), "Start another: tight, room for 4 but the CPU is saturated · main is full, switch first (2 of 4 have room)"),
    ("cpu", "yes", "tight", 4, ("cpu",), "Start another: tight, room for 4 but the CPU is saturated"),
    ("cpu", "moves", "tight", 4, ("cpu", "quota_switch"), "Start another: tight, room for 4 but the CPU is saturated"),
    ("calm", "unknown", "unknown", 4, ("quota_unknown",), "Start another: by memory alone, yes, room for 4 · accounts not read"),
    ("calm", "full", "no", 4, ("quota_full",), "Start another: no, 0 of 4 accounts have room · next 00:00"),
    ("calm", "switch", "tight", 4, ("quota_switch",), "Start another: tight, room for 4 · main is full, switch first (2 of 4 have room)"),
    ("calm", "yes", "yes", 4, (), "Start another: yes, room for 4 · main 5h 42%"),
    ("calm", "moves", "yes", 4, ("quota_switch",), "Start another: yes, room for 4 · main is full, auto-switch moves on (2 of 4 have room)"),
]  # fmt: skip


def test_every_machine_row_crossed_with_every_quota_row() -> None:
    """No if either half says no; else unknown if either is unknown; else tight if either
    is; else yes. Reasons most binding first: ``memory_critical``, ``quota_full``, then the
    machine's, then the quota's. The sentence is the model's, so every surface says it."""
    assert len(EXPECTED) == len(MACHINE_ROWS) * len(QUOTA_ROWS) == 55
    pairs = {(m, q) for m, q, *_ in EXPECTED}
    assert pairs == set(itertools.product(MACHINE_ROWS, QUOTA_ROWS)), "the table must cover every pair"
    wrong = []
    for machine, quota, verdict, number, reasons, sentence in EXPECTED:
        cap, settings = MACHINE_ROWS[machine]
        got = control.start_another(cap, QUOTA_ROWS[quota], now=NOW, settings=settings)
        if (got.verdict, got.number, got.reasons, got.sentence, got.schema) != (verdict, number, reasons, sentence, "bswap.start/1"):
            wrong.append(((machine, quota), got))
    assert not wrong, "\n".join(repr(item) for item in wrong)


def test_the_reading_of_4_december_at_18_07_is_tight_never_yes() -> None:
    """The red team's case (SPEC 13.1): a single reading gave ``+3`` and ``calm`` while
    memory pressure read ``warning``. A plain "yes" there would have been wrong."""
    reading = _cap(
        headroom=3,
        state="calm",
        machine=_machine("warning", swap_used=int(27.5 * GIB), swap_total=29 * GIB),
    )
    gate = control.QuotaGate(default_alias="main", default_has_room=True, rooms=(2, 4), window="5h", pct=42.0)
    got = control.start_another(reading, gate, now=NOW, settings=ON)
    assert (got.verdict, got.number, got.reasons) == ("tight", 3, ("pressure_warning",)), got
    assert got.sentence == "Start another: tight, +3 by free memory but memory pressure is high", got.sentence


def test_pressure_that_was_high_within_the_window_keeps_the_answer_tight() -> None:
    """The kernel's level dipped to normal for 30 to 210 s about seven times an hour on the
    evening this was measured (SPEC 13.4): read from this pass alone, the answer would say
    yes for half a minute in the middle of a warning. It reads the worst level of the
    engine's three-minute window, and a critical level is never a yes either."""
    gate = QUOTA_ROWS["yes"]

    def verdict(**cap: Any) -> tuple[str, tuple[str, ...]]:
        got = control.start_another(_cap(headroom=3, **cap), gate, now=NOW, settings=ON)
        return got.verdict, got.reasons

    assert verdict(machine=_machine("normal"), pressure_recent="warning") == ("tight", ("pressure_warning",))
    assert verdict(machine=_machine("normal"), pressure_recent="critical") == ("tight", ("pressure_warning",))
    assert verdict(machine=_machine("normal"), pressure_recent="normal") == ("yes", ())
    # A reading with no window (an older snapshot) falls back to this pass's own level.
    assert verdict(machine=_machine("normal")) == ("yes", ())
    assert verdict(machine=_machine("warning")) == ("tight", ("pressure_warning",))
    # Critical for less than the 30 s the critical state needs: the state is still calm.
    assert verdict(machine=_machine("critical"), state="calm") == ("tight", ("pressure_warning",))


def test_the_share_of_swap_in_use_changes_nothing() -> None:
    """macOS grows its swap files with use: about 95 % of swap was in use at every reading
    of 4 December, the calm one included (SPEC 13.1). The verdict must not read it."""
    gate = QUOTA_ROWS["yes"]
    for machine_row in ("calm", "pressure", "few_left"):
        cap, settings = MACHINE_ROWS[machine_row]
        base = control.start_another(cap, gate, now=NOW, settings=settings)
        for used, total in ((0, 0), (int(16.8 * GIB), 18 * GIB), (int(39.6 * GIB), 42 * GIB), (42 * GIB, 42 * GIB), (1, 64 * GIB)):
            moved = CapacitySnapshot(**{**cap.__dict__, "machine": _machine(cap.machine.pressure, swap_used=used, swap_total=total)})
            assert control.start_another(moved, gate, now=NOW, settings=settings) == base, (machine_row, used, total)


def test_a_reading_older_than_three_intervals_is_not_current() -> None:
    """Until now ``stale`` was set only when a pass failed, so a stalled worker left the
    last ``+6`` standing (SPEC 13.8). 3 intervals of 10 s is 30 s; the monitor hands back
    the same reading for up to a minute while nothing moves, so the worker's own record of
    the last answered pass counts too."""
    cap = _cap(sampled_at=NOW - 30)
    assert control.capacity_is_current(cap, now=NOW, interval=10)
    assert not control.capacity_is_current(cap, now=NOW + 0.5, interval=10)
    assert control.capacity_is_current(cap, now=NOW + 0.5, interval=10, read_at=NOW - 1)
    assert not control.capacity_is_current(cap, now=NOW + 60, interval=10, read_at=NOW - 1)
    assert control.capacity_is_current(_cap(sampled_at=NOW - 89), now=NOW, interval=30)
    assert not control.capacity_is_current(_cap(sampled_at=NOW - 91), now=NOW, interval=30)
    assert not control.capacity_is_current(None, now=NOW, interval=10)
    assert not control.capacity_is_current(_cap(ok=False), now=NOW, interval=10)
    assert not control.capacity_is_current(_cap(stale=True), now=NOW, interval=10)
    old = control.start_another(cap, QUOTA_ROWS["yes"], now=NOW + 0.5, settings=ON)
    assert (old.verdict, old.number, old.reasons) == ("unknown", None, ("machine_stale",)), old
    # The interval is the setting's: at 60 s the same reading is young.
    young = control.start_another(cap, QUOTA_ROWS["yes"], now=NOW + 0.5, settings={"capacity_interval_seconds": 60})
    assert young.verdict == "yes", young


def test_capacity_off_is_the_setting_and_no_reading_yet_is_not_read() -> None:
    """Before the panel's first Capacity pass the room is built with no reading, and it
    said "Capacity is off" for a second although the setting was on (the panel's log,
    4 December). Off is the setting's word only: on with no reading yet, the machine has
    not been read. Whatever the quota says, an unknown machine never reads yes."""
    off = {"capacity_enabled": False, "capacity_interval_seconds": 10}
    on = {"capacity_enabled": True, "capacity_interval_seconds": 10}
    for gate in QUOTA_ROWS.values():
        for settings in (ON, on):
            got = control.start_another(None, gate, now=NOW, settings=settings)
            assert got.verdict in ("unknown", "no") and got.number is None, got
            assert "machine_unknown" in got.reasons and "capacity_off" not in got.reasons, got
        for reading in (None, _cap()):
            got = control.start_another(reading, gate, now=NOW, settings=off)
            assert got.verdict in ("unknown", "no") and "capacity_off" in got.reasons and got.number is None, got
    yes = QUOTA_ROWS["yes"]
    first = control.start_another(None, yes, now=NOW, settings=on)
    assert (first.reasons, first.sentence) == (
        ("machine_unknown",), "Start another: unknown, machine not read · 3 of 4 accounts have room"), first
    unread = control.start_another(None, QUOTA_ROWS["unknown"], now=NOW, settings=on)
    assert unread.sentence == "Start another: unknown, machine not read · accounts not read", unread
    switched_off = control.start_another(None, yes, now=NOW, settings=off)
    assert (switched_off.reasons, switched_off.sentence) == (
        ("capacity_off",), "Start another: unknown, Capacity is off · 3 of 4 accounts have room"), switched_off
    # Through the room the worker builds: on and unread is not "off", and it is no figure.
    early = control.build([], None, None, yes, account_of=lambda _s: "", now=NOW, settings=on)
    assert early.start.sentence == "Start another: unknown, machine not read · 3 of 4 accounts have room"
    assert not control.machine_current(early)
    figureless = control.start_another(_cap(headroom=None), QUOTA_ROWS["yes"], now=NOW, settings=ON)
    assert (figureless.verdict, figureless.reasons) == ("unknown", ("machine_unknown",)), figureless
    # Only the default login is known and it has room, with no rooms counted: yes.
    alone = control.start_another(_cap(), control.QuotaGate(default_alias="main", default_has_room=True), now=NOW, settings=ON)
    assert (alone.verdict, alone.sentence) == ("yes", "Start another: yes, room for 4"), alone
    room = control.build([], None, None, QUOTA_ROWS["yes"], account_of=lambda _s: "", now=NOW, settings=ON)
    assert not control.machine_current(room) and control.machine_current(
        control.build([], _cap(), None, QUOTA_ROWS["yes"], account_of=lambda _s: "", now=NOW, settings=ON)
    )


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
