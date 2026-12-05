"""`bswap capacity sessions` marks what can be ended; `bswap capacity end <name>` (SPEC-CAPACITY 15.6).

What each test holds, and why it matters:

* `bswap capacity sessions` marks exactly the rows `bswap capacity end` would take, and says
  once what the mark means; a working row carries no mark;
* `bswap capacity end <name>` takes the name of one listed session as `bswap capacity
  sessions` prints it: whole, or cut with its ellipsis at 28 characters, which matches by the
  part before it (review C3: a long name copied from the table found nothing). None or
  several matches: refused, nothing asked, and the sessions that can be ended are listed. A
  typed near-miss must never end a neighbour;
* with Capacity off nothing read the session's process start, so nothing is offered and the
  refusal says the process was not read (review S2): a start rebuilt from the registry's
  whole seconds would always be refused as another process;
* a session that may not be ended is refused with its reason;
* it says what will happen (the sheet's words: memory, conversation saved, how to resume),
  asks [y/N] on a terminal and refuses without one; there is no --yes: ending a person's
  session is never scripted past a question;
* after yes it reads the session again: one that started working in between is refused and
  nothing is sent; one still idle gets one SIGTERM, and the panel is woken;
* no folder or argv reaches any stream.

Nothing here signals anything: the killer is a recorder, the process table a StaticTable with
synthetic names, the fleet rows literals.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_session_end_cli.py
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import signal
import sys
import traceback
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_capacity_cli as base  # noqa: E402
from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

NOW = base.FIXED_NOW
MIB = 1024**2
CANARY = "END_CLI_CANARY_8P3_do_not_leak"
IDLE_PID, BUSY_PID = 100, 200
IDLE_START = NOW - 7200.0
BUSY_START = NOW - 3600.0


def _row(pid: int, name: str, start: float, **over: Any) -> fleet_mod.SessionRow:
    base_row: dict[str, Any] = dict(
        pid=pid, cwd=f"/clients/{CANARY}/{name}", name=name, status="idle", status_since=NOW - 1800,
        entrypoint="cli", proc_start=start, session_id=f"{pid:08x}-bbbb-4000-8000-{pid:012x}",
    )
    base_row.update(over)
    return fleet_mod.SessionRow(**base_row)


IDLE = _row(IDLE_PID, "orbit-7c", IDLE_START)
BUSY = _row(BUSY_PID, "lumen", BUSY_START, status="busy", status_since=NOW - 20)
ROWS = (IDLE, BUSY)


def _table() -> StaticTable:
    procs = base._procs()
    procs[IDLE_PID] = base._proc(50, 600, ("claude", CANARY), base.CLAUDE, comm="9.9.9",
                                 cwd=f"/clients/{CANARY}/orbit-7c", start_us=int(IDLE_START * 1_000_000) + 437_219)
    procs[BUSY_PID] = base._proc(50, 300, ("claude",), base.CLAUDE, comm="9.9.9",
                                 cwd=f"/clients/{CANARY}/lumen", start_us=int(BUSY_START * 1_000_000))
    return StaticTable(procs, base._host())


class _Killer:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def __call__(self, pid: int, sig: int) -> None:
        self.calls.append((pid, sig))


def _end(args: list[str], *, rows: Any = ROWS, answer: str = "y", terminal: bool = True,
         reads: Any = None, live_flag: str | None = "1",
         settings: dict[str, Any] | None = None) -> tuple[int, str, str, _Killer, list[str], list[int]]:
    """Run `bswap capacity end` with its seams. Returns (rc, out, err, killer, prompts, wakes)."""
    killer, prompts, wakes = _Killer(), [], []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return answer

    out, err = io.StringIO(), io.StringIO()
    with base._isolated(table=_table(), fleet_rows=tuple(rows), live_flag=live_flag, settings=settings):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = bswap_cli._cmd_capacity_end(
                args, read_sessions=reads, killer=killer, ask=ask, is_terminal=lambda: terminal,
                waker=lambda: wakes.append(1), now=lambda: NOW)
    return rc, base._plain(out.getvalue()), base._plain(err.getvalue()), killer, prompts, wakes


def test_sessions_marks_exactly_the_rows_that_can_be_ended() -> None:
    with base._isolated(table=_table(), fleet_rows=ROWS):
        rc, out, err = base._run(["capacity", "sessions"])
    text = base._plain(out)
    assert rc == 0 and err == "", (rc, err)
    assert re.search(r"^\s*orbit-7c\s.*idle 30m\+\s+· can end$", text, re.M), text
    assert re.search(r"^\s*lumen\s.*working$", text, re.M), "a working row carries no mark"
    assert text.count("· can end") == 2, "one mark on the row and one line saying what it means"
    assert "bswap capacity end <name>" in text and CANARY not in text, text


def test_end_says_what_will_happen_asks_and_sends_one_signal_then_wakes_the_panel() -> None:
    rc, out, err, killer, prompts, wakes = _end(["orbit-7c"])
    assert rc == 0, (rc, out, err)
    assert killer.calls == [(IDLE_PID, int(signal.SIGTERM))], killer.calls
    assert prompts == ["End it? [y/N] "] and wakes == [1], (prompts, wakes)
    assert "End orbit-7c?" in out and "idle for 30 minutes" in out and "700 MB" in out, out  # 600 MB and its 100 MB child
    assert "conversation is saved" in out and "claude --resume" in out, out
    assert CANARY not in out + err and "/clients/" not in out + err


def test_no_terminal_or_a_no_ends_nothing_and_there_is_no_yes() -> None:
    rc, _out, err, killer, prompts, wakes = _end(["orbit-7c"], terminal=False)
    assert (rc, killer.calls, prompts, wakes) == (1, [], [], []), (rc, err)
    assert "no terminal" in err, err
    rc, out, _err, killer, prompts, _w = _end(["orbit-7c"], answer="n")
    assert (rc, killer.calls, len(prompts)) == (1, [], 1) and "Nothing was ended." in out
    rc, _out, err, killer, prompts, _w = _end(["orbit-7c", "--yes"])
    assert (rc, killer.calls, prompts) == (2, [], []) and "no --yes" in err, err
    with base._isolated(table=_table(), fleet_rows=ROWS):
        rc, _o, err = base._run(["capacity", "end", "orbit-7c", "--yes"])
    assert rc == 2 and "no --yes" in base._plain(err), "the dispatch reaches the same refusal"


def test_none_or_several_matches_are_refused_and_list_the_candidates() -> None:
    rc, _out, err, killer, prompts, _w = _end(["orbit"])
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "No live session is named 'orbit'" in err and "  orbit-7c  (idle 30m+)" in err, err
    assert "lumen" not in err, "only the sessions that can be ended are offered"
    twins = (_row(IDLE_PID, "twin", IDLE_START), _row(BUSY_PID, "twin", BUSY_START, status_since=NOW - 1800))
    rc, _out, err, killer, prompts, _w = _end(["twin"], rows=twins)
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "2 sessions are named 'twin'" in err, err


LONG = "orbit-7c-with-a-rather-long-name"
"""32 characters: `bswap capacity sessions` prints the first 27 and an ellipsis."""


def _printed_name(rows: Any) -> str:
    """The name cell of the row marked `can end`, exactly as `bswap capacity sessions` prints it."""
    with base._isolated(table=_table(), fleet_rows=tuple(rows)):
        rc, out, _err = base._run(["capacity", "sessions"])
    assert rc == 0, out
    marked = [ln for ln in base._plain(out).splitlines() if ln.rstrip().endswith("· can end")]
    assert len(marked) == 1, out
    return marked[0].split()[0]


def test_a_long_name_copied_from_sessions_ends_that_session() -> None:
    rows = (_row(IDLE_PID, LONG, IDLE_START), BUSY)
    printed = _printed_name(rows)
    assert printed == "orbit-7c-with-a-rather-long…", printed  # literal: 27 characters and the ellipsis
    rc, out, err, killer, prompts, _w = _end([printed], rows=rows)
    assert rc == 0 and killer.calls == [(IDLE_PID, int(signal.SIGTERM))] and len(prompts) == 1, (rc, out, err)
    assert f"End {LONG}?" in out, "the question names the whole session, not the cut"


def test_a_cut_name_that_fits_several_or_none_ends_nothing() -> None:
    """A cut name that two sessions share is refused and both whole names are listed; the
    part before the ellipsis typed without it is a near-miss and is refused too."""
    twins = (_row(IDLE_PID, LONG, IDLE_START),
             _row(BUSY_PID, LONG[:-5] + "-twin", BUSY_START, status_since=NOW - 1800))
    rc, _out, err, killer, prompts, _w = _end(["orbit-7c-with-a-rather-long…"], rows=twins)
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "2 sessions are named 'orbit-7c-with-a-rather-long…'" in err, err
    assert f"  {LONG}  (" in err and f"  {LONG[:-5]}-twin  (" in err, err
    for near in ("orbit-7c-with-a-rather-long", "lumen-a…", "…"):
        rc, _out, err, killer, prompts, _w = _end([near], rows=(_row(IDLE_PID, LONG, IDLE_START), BUSY))
        assert (rc, killer.calls, prompts) == (1, [], []), (near, err)
        assert "No live session is named" in err, (near, err)
    # A 27-character name is printed whole, never cut: its name with an ellipsis added names
    # no printed row, so it is refused rather than read as a cut.
    whole = "orbit-7c-with-a-rather-long"
    rc, _out, err, killer, prompts, _w = _end([whole + "…"], rows=(_row(IDLE_PID, whole, IDLE_START), BUSY))
    assert (rc, killer.calls, prompts) == (1, [], []) and "No live session is named" in err, err


def test_with_capacity_off_nothing_is_offered_and_the_refusal_says_why() -> None:
    off = {"capacity_enabled": False}
    rc, _out, err, killer, prompts, _w = _end(["orbit-7c"], settings=off)
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "orbit-7c cannot be ended from here: its process not read." in err, err
    rc, _out, err, killer, prompts, _w = _end(["nobody"], settings=off)
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "the processes of the idle sessions could not be read" in err, err
    assert "none has been idle for 15 minutes" not in err, "orbit-7c has been idle 30 minutes: that would be false"


def test_a_session_that_may_not_be_ended_is_refused_with_its_reason() -> None:
    rc, _out, err, killer, prompts, _w = _end(["lumen"])
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "lumen cannot be ended from here: working." in err, err


def test_a_session_that_started_working_after_the_question_is_refused() -> None:
    """The person answered after a while; the second reading finds the session busy."""
    seen: list[int] = []

    def reads() -> tuple[Any, ...]:
        seen.append(1)
        if len(seen) == 1:
            return ROWS
        return (_row(IDLE_PID, "orbit-7c", IDLE_START, status="busy", status_since=NOW - 5), BUSY)

    rc, _out, err, killer, prompts, wakes = _end(["orbit-7c"], reads=reads)
    assert len(seen) == 2, "the registry is read again after the answer"
    assert (rc, killer.calls, wakes, len(prompts)) == (1, [], [], 1), err
    assert "no longer idle" in err, err


def test_under_the_test_switch_nothing_live_is_read() -> None:
    rc, _out, err, killer, prompts, _w = _end(["orbit-7c"], live_flag=None)
    assert (rc, killer.calls, prompts) == (1, [], []), err
    assert "Nothing was ended" in err, err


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
