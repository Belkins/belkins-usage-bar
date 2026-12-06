"""The control room's contract: what the Mac tab, the title, the native menus and the CLI
are written against (``SPEC-CAPACITY.md`` section 13.2).

The model lane goes first and alone; two drawing lanes code against these names in
parallel. Every name, field, default, literal and signature they import is pinned here,
written out as literals, so a rename or a changed default fails in this one file rather
than in a surface that silently draws the wrong thing.

===  ============================================================  =========================================================
 1   the vocabularies and the design numbers                       :func:`test_the_vocabularies_and_design_numbers_are_the_contract`
 2   the six frozen shapes, field by field, defaults included      :func:`test_the_shapes_keep_their_fields_and_defaults`
 3   the functions keep their signatures                           :func:`test_the_functions_keep_their_signatures`
 4   the fleet, the store and the snapshot carry the new fields    :func:`test_the_fleet_the_store_and_the_snapshot_carry_the_new_fields`
 5   the module imports bare, under ``-W error``                   :func:`test_the_control_module_imports_bare_with_warnings_as_errors`
 6   the JSON keeps its schema and its keys                        :func:`test_the_json_keeps_its_schema_and_its_keys`
 7   the day key and the percent are the shared contracts' own     :func:`test_the_day_key_and_the_percent_are_the_shared_contracts`
===  ============================================================  =========================================================

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_control_contract.py
"""

from __future__ import annotations

import dataclasses
import inspect
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import control, fleet  # noqa: E402
from cc_usage_widget.attribution import AttributionStore  # noqa: E402


def _fields(cls: Any) -> list[tuple[str, Any]]:
    out = []
    for item in dataclasses.fields(cls):
        if item.default is not dataclasses.MISSING:
            default: Any = item.default
        elif item.default_factory is not dataclasses.MISSING:  # type: ignore[misc]
            default = ("factory", item.default_factory())  # type: ignore[misc]
        else:
            default = "<required>"
        out.append((item.name, default))
    return out


def test_the_vocabularies_and_design_numbers_are_the_contract() -> None:
    """The words a surface switches on, in their order, and the numbers of SPEC 13.2."""
    assert control.SESSION_STATES == ("credits", "limit", "waiting", "working", "background", "shell", "idle", "")
    assert control.SPEND_NOTES == ("", "helper", "off", "none_yet")
    assert control.VERDICTS == ("yes", "tight", "no", "unknown")
    assert control.REASONS == (
        "memory_critical", "quota_full", "swapping", "memory_wall", "no_headroom", "wall_near",
        "pressure_warning", "few_left", "heat", "cpu", "quota_switch", "quota_unknown", "quota_stale",
        "machine_unknown", "machine_stale", "capacity_off",
    )  # fmt: skip  (wave 3 placed memory_wall and wall_near by how binding they are, SPEC 15.7)
    assert control.END_IDLE_SECONDS == 900.0  # SPEC 15.6
    assert control.SAVER_APP_FLOOR == 4 * 1024**3  # SPEC 15.7
    assert control.BACKGROUND_AFTER_SECONDS == 300.0
    assert control.STALE_INTERVALS == 3
    assert control.FOOTPRINT_SORT_STEP == 100 * 1024 * 1024  # kept for readers that import it
    assert control.MEMORY_HOLD == 50 * 1024 * 1024
    assert control.START_TOLERANCE_SECONDS == 2.0
    assert control.DISPLAY_MEMORY_STEP == 100 * 1024 * 1024 and control.DISPLAY_SPEND_STEP == 0.10
    assert (control.JSON_SCHEMA, control.START_SCHEMA) == ("bswap.control/1", "bswap.start/1")
    assert (control.NOTE_MEMORY_UNKNOWN, control.NOTE_SPEND_OFF) == ("memory not read", "spend not counted")


def test_the_shapes_keep_their_fields_and_defaults() -> None:
    """Field names, order and defaults are what the drawing lanes read; all six are frozen."""
    # SPEC-CAPACITY 18.1 adds top_model and workflow_usd LAST, with defaults; review O6 adds
    # workflow_unpriced after them.
    assert _fields(control.SessionSpend) == [
        ("usd", "<required>"), ("tokens", 0), ("unpriced_tokens", 0), ("workflow_runs", 0),
        ("top_model", ""), ("workflow_usd", None), ("workflow_unpriced", 0),
    ]  # fmt: skip
    assert _fields(control.SpendToday) == [("day", "<required>"), ("by_session", "<required>")]
    assert _fields(control.QuotaGate) == [
        ("default_alias", ""), ("default_has_room", None), ("rooms", None), ("autoswitch", False),
        ("window", ""), ("pct", None), ("next_reset", ""), ("usage_age", None),
    ]  # fmt: skip  (usage_age: SPEC 17.3, the new last field)
    assert _fields(control.SessionLine) == [
        ("pid", "<required>"), ("start_us", 0), ("session_id", ""), ("name", ""), ("place", ""),
        ("slot", None), ("account", ""), ("pinned", False), ("next_account", ""),
        ("status", ""), ("state", ""), ("state_since", None), ("helper", False),
        ("footprint", None), ("cpu_pct", None), ("procs", None),
        ("usd", None), ("tokens", None), ("unpriced_tokens", 0), ("spend_note", ""),
        ("workflow_runs", 0), ("hit_rate_limit", False), ("latched_credits", False),
        ("org_shifted", False), ("can_end", False), ("end_note", ""),
        # SPEC-CAPACITY 18.1: the facts of a row, LAST and in this order.
        ("model", ""), ("context_tokens", None), ("growth", None), ("children", ()),
        ("workflow_usd", None), ("parent", ""), ("facts", ()),
        # Review O6: the unpriced tokens of its workflow runs, LAST.
        ("workflow_unpriced", 0),
        # Y17 of the wave 7 fix round: the row a shared session id's spend is counted with, LAST.
        ("spend_with", ""),
    ]  # fmt: skip
    assert _fields(control.Saver) == [
        ("key", "<required>"), ("title", "<required>"), ("figure", "<required>"), ("bytes", "<required>"),
        ("action", ""),
    ]  # fmt: skip
    assert _fields(control.StartAnother) == [
        ("verdict", "<required>"), ("number", None), ("reasons", ()), ("sentence", ""), ("schema", "bswap.start/1"),
        ("machine", ""), ("quota", ""),
    ]  # fmt: skip
    assert _fields(control.ControlRoom) == [
        ("built_at", "<required>"), ("sessions", ()), ("helpers", ()),
        ("start", control.StartAnother("unknown")), ("spend_day", ""), ("notes", ()),
        ("helpers_footprint", None), ("savers", ()),
    ]  # fmt: skip
    for cls in (control.SessionSpend, control.SpendToday, control.QuotaGate, control.SessionLine, control.StartAnother, control.ControlRoom, control.Saver):
        assert cls.__dataclass_params__.frozen, cls  # type: ignore[attr-defined]


def _signature(func: Any) -> list[tuple[str, str, Any]]:
    return [
        (p.name, p.kind.name, "<required>" if p.default is inspect.Parameter.empty else p.default)
        for p in inspect.signature(func).parameters.values()
    ]


def test_the_functions_keep_their_signatures() -> None:
    """SPEC 13.2's signatures, plus the two helpers this lane adds (``read_at`` /
    ``capacity_read_at``: when the worker last had a capacity pass answered)."""
    P, K = "POSITIONAL_OR_KEYWORD", "KEYWORD_ONLY"
    assert _signature(control.session_state) == [
        ("status", P, "<required>"), ("since", P, "<required>"), ("now", K, "<required>"),
        ("latched_credits", K, False), ("hit_rate_limit", K, False),
    ]  # fmt: skip
    assert _signature(control.duration_bucket) == [("seconds", P, "<required>")]
    assert _signature(control.join_sessions) == [
        ("rows", P, "<required>"), ("capacity", P, "<required>"), ("spend", P, "<required>"),
        ("account_of", K, "<required>"), ("now", K, "<required>"), ("previous", K, None),
    ]  # fmt: skip
    assert _signature(control.start_another) == [
        ("capacity", P, "<required>"), ("quota", P, "<required>"), ("now", K, "<required>"),
        ("settings", K, "<required>"), ("read_at", K, None),
    ]  # fmt: skip
    assert _signature(control.build) == [
        ("rows", P, "<required>"), ("capacity", P, "<required>"), ("spend", P, "<required>"),
        ("quota", P, "<required>"), ("account_of", K, "<required>"), ("now", K, "<required>"),
        ("settings", K, "<required>"), ("capacity_read_at", K, None), ("previous", K, None),
    ]  # fmt: skip
    assert _signature(control.to_json) == [("room", P, "<required>")]
    assert _signature(control.capacity_is_current) == [
        ("capacity", P, "<required>"), ("now", K, "<required>"), ("interval", K, "<required>"), ("read_at", K, None),
    ]  # fmt: skip
    assert _signature(control.display_key) == [("room", P, "<required>")]
    assert _signature(control.clock_key) == [("room", P, "<required>"), ("now", K, "<required>")]
    assert _signature(control.machine_current) == [("room", P, "<required>")]


def test_the_fleet_the_store_and_the_snapshot_carry_the_new_fields() -> None:
    """``SessionRow`` gains three fields WITH defaults at its end, so every existing
    constructor keeps working; the store gains ``session_index``; the snapshot ``control``."""
    names = [item.name for item in dataclasses.fields(fleet.SessionRow)]
    # Wave 1's fixes lane adds ``limit_since`` after them, with a default (SPEC-CAPACITY 13.10).
    # Wave 5's own lane adds ``context_tokens`` LAST, with a default (SPEC-CAPACITY 17.8).
    # Wave 6's rows lane adds ``parent_session_id`` LAST, with a default (SPEC-CAPACITY 18.1).
    assert names[-6:] == [
        "status_since", "entrypoint", "proc_start", "limit_since", "context_tokens", "parent_session_id"], names
    plain = fleet.SessionRow(pid=1, cwd="/work/orbit")
    assert (plain.status_since, plain.entrypoint, plain.proc_start, plain.limit_since) == (None, "", None, None)
    assert plain.context_tokens is None and plain.parent_session_id == ""
    assert _signature(AttributionStore.session_index) == [
        ("self", "POSITIONAL_OR_KEYWORD", "<required>"), ("day", "POSITIONAL_OR_KEYWORD", "<required>"),
        ("pricing", "POSITIONAL_OR_KEYWORD", None),
    ]  # fmt: skip
    from cc_usage_widget.app import UiSnapshot

    assert UiSnapshot().control is None
    # Each wave added its field at the end, with a default: the control room, then the worktrees,
    # then the heavy-check queue (SPEC-CAPACITY 15.7, wave 3's wiring lane), then the offers to
    # quit or restart the big apps (16.3, wave 4's apps lane).
    # Wave 5 then the needs-you answer and the vendor lines (SPEC-CAPACITY 17.1, 17.2), in that order.
    # Wave 7 then what the MCP servers cost, the tuning report and the containers read (SPEC-CAPACITY
    # 19.1 to 19.3), in that order: three lanes build them and the view lane reads them by name.
    assert [item.name for item in dataclasses.fields(UiSnapshot)][-9:] == [
        "control", "worktrees", "queue", "apps", "needs", "vendors", "mcp", "tuning", "containers"]
    assert UiSnapshot().needs is None and UiSnapshot().vendors == ()
    assert UiSnapshot().mcp is None and UiSnapshot().tuning is None and UiSnapshot().containers is None
    assert UiSnapshot().worktrees is None
    assert UiSnapshot().queue is None
    assert UiSnapshot().apps == ()


def test_the_control_module_imports_bare_with_warnings_as_errors() -> None:
    """The CLI runs on a bare interpreter: the model must import with ``rumps`` and
    ``claude_swap`` masked, and must not pull in the app, the themes or either of them."""
    code = (
        "import sys\n"
        "sys.modules['claude_swap'] = None\n"
        "sys.modules['rumps'] = None\n"
        "from cc_usage_widget import control\n"
        "bad = sorted(m for m in sys.modules if m in ('cc_usage_widget.app', 'cc_usage_widget.themes', 'cc_usage_widget.attribution'))\n"
        "print('ok', control.VERDICTS[0], bad)\n"
    )
    done = subprocess.run(
        [sys.executable, "-W", "error", "-c", code],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0 and done.stdout.strip() == "ok yes []", (done.stdout, done.stderr)


def test_the_day_key_and_the_percent_are_the_shared_contracts() -> None:
    """The spend join compares the store's day with the room's as exact strings: a copy of
    the formatter that drifted would turn every row's spend into "off" with no error, so the
    model uses :mod:`contracts`' own (review S5), as attribution does. Same for the percent."""
    from cc_usage_widget import contracts

    assert control.local_day_key is contracts.local_day_key
    assert control.format_pct is contracts.format_pct
    assert not hasattr(control, "_local_day") and not hasattr(control, "_pct_text"), "a private copy is back"
    at = 1_795_000_000.0
    spend = control.SpendToday(day=contracts.local_day_key(at), by_session={})
    room = control.build((), None, spend, None, account_of=lambda _s: "", now=at, settings={})
    assert control.NOTE_SPEND_OFF not in room.notes, room.notes


def test_the_json_keeps_its_schema_and_its_keys() -> None:
    """``bswap.control/1`` is read by agents: its keys are a contract like any name."""
    line = control.SessionLine(pid=7, session_id="0f0e0d0c-1111-4000-8000-000000000007", name="orbit-7c", place="orbit")
    helper = control.SessionLine(pid=8, helper=True, footprint=150 * 1024 * 1024)
    room = control.ControlRoom(built_at=1.0, sessions=(line,), helpers=(helper,))
    out = control.to_json(room)
    assert list(out) == ["schema", "start_another", "sessions", "helpers", "savers"], out
    assert out["schema"] == "bswap.control/1"
    assert out["start_another"] == {"schema": "bswap.start/1", "verdict": "unknown", "number": None, "reasons": [], "sentence": "", "machine": "", "quota": ""}
    assert list(out["sessions"][0]) == [
        "name", "place", "account", "pinned", "status", "state", "state_since", "footprint", "cpu_pct",
        "procs", "spend", "spend_note", "flags", "session_id", "can_end",
        # SPEC-CAPACITY 18.1: six keys more, LAST.
        "pid", "model", "tokens", "context_tokens", "growth_per_min", "parent",
        # Y17 of the wave 7 fix round: one key more, LAST.
        "spend_with",
    ]  # fmt: skip
    assert out["helpers"] == {"count": 1, "footprint": 150 * 1024 * 1024}, out["helpers"]
    assert control.to_json(None)["sessions"] == []
    saver = control.Saver(key="idle_sessions", title="2 idle sessions", figure="1.0 GB", bytes=1024**3, action="sessions")
    out = control.to_json(control.ControlRoom(built_at=1.0, savers=(saver,)))
    assert out["savers"] == [{"key": "idle_sessions", "title": "2 idle sessions", "bytes": 1024**3, "action": "sessions"}]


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
