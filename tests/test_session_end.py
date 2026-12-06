"""Ending an idle session (SPEC-CAPACITY 15.6): ``session_end.end`` and the sheet's words.

What each test holds, and why it matters:

* an idle session of this user, idle for 900 s or more, gets exactly one SIGTERM to its root
  and nothing else: ending is a request to quit (the probe of 15.1 saw the conversation
  survive it), never a kill, and never a second signal a person did not say yes to;
* the 900 s bound holds from both sides at the second reading: a session idle for 899 s
  may be someone reading the last answer;
* every refusal of the second reading holds on its own: gone, a pid now held by another
  process (by the table's start or by the registry's), another user's process, a helper,
  a process the registry does not list, a record with no process start, this process,
  and a session that is no longer idle (working, waiting, at a limit, out of credits, no
  stamp). The row a person clicked can be a minute old; only a fresh reading may decide;
* with no killer given, a process under the test switch signals nothing: no test can reach
  a real process through the default killer;
* a killer that fails, a registry that could not be read and a table that raises end in
  ``failed`` with a fixed sentence and no further signal;
* one log line per call, the outcome and the refusal code, with no name, id or folder;
* the sheet names the session, says how long it has been idle, how much memory it holds,
  that its conversation is saved and how to resume it, and carries no path.

Nothing here signals anything: the killer is a recorder, every pid is a literal in a
StaticTable, and the default killer is replaced by a recorder where a test needs to prove
it was never reached.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_session_end.py
"""

from __future__ import annotations

import dataclasses
import os
import re
import signal
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder, never signal from a test
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import control, fleet, session_end  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.capacity import SessionLoad  # noqa: E402

UID = os.getuid()
OTHER_UID = 88 if UID != 88 else 89
MIB = 1024**2
NOW = 1_796_100_000.0
PID = 4242
START_S = 1_796_000_000.0
START_US = int(START_S * 1_000_000)
CANARY = "SESSION_END_CANARY_4K8_do_not_leak"


def _row(**over: Any) -> fleet.SessionRow:
    """A person's session in the registry: idle for 1,000 s, its start known."""
    base: dict[str, Any] = dict(
        pid=PID, cwd=f"/clients/{CANARY}/orbit", name="orbit-7c", status="idle", status_since=NOW - 1000,
        entrypoint="cli", proc_start=START_S, session_id="0f0e0d0c-1111-4000-8000-000000004242",
    )
    base.update(over)
    return fleet.SessionRow(**base)


def _table(**over: Any) -> StaticTable:
    proc: dict[str, Any] = dict(ppid=900, uid=UID, ruid=UID, start_us=START_US, footprint=600 * MIB,
                                argv=("claude", CANARY), cwd=f"/clients/{CANARY}/orbit")
    proc.update(over)
    return StaticTable({PID: proc, 900: dict(ppid=1, uid=UID, ruid=UID, start_us=START_US - 5)})


class _Killer:
    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[int, int]] = []
        self.error = error

    def __call__(self, pid: int, sig: int) -> None:
        self.calls.append((pid, sig))
        if self.error is not None:
            raise self.error


def _end(rows: Any = None, table: Any = None, *, killer: Any = None, now: float = NOW, pid: int = PID,
         start_us: int = START_US, log: Any = None) -> tuple[session_end.EndResult, _Killer]:
    rec = killer if killer is not None else _Killer()
    result = session_end.end(pid, start_us, sessions=(_row(),) if rows is None else rows,
                             table=_table() if table is None else table, killer=rec, log=log, now=now)
    return result, rec


# ---------------------------------------------------------------------------
# the one signal
# ---------------------------------------------------------------------------


def test_an_idle_session_gets_one_sigterm_to_its_root_and_nothing_else() -> None:
    """The whole action is one request to quit, sent to the session's own pid. A second
    signal, a SIGKILL or a signal to its children would be a force path nobody agreed to."""
    result, killer = _end()
    assert (result.outcome, result.refusal) == ("sent", ""), result
    assert killer.calls == [(PID, int(signal.SIGTERM))], killer.calls
    assert result.ok and (result.pid, result.start_us) == (PID, START_US)


def test_the_idle_bound_is_900_seconds_from_both_sides() -> None:
    """At the second reading the session must still have been idle for 900 s: at 899 s it
    is refused and nothing is sent; at 900 s it is ended."""
    young, killer = _end(rows=(_row(status_since=NOW - 899),))
    assert (young.outcome, young.refusal) == ("refused", "not_idle") and killer.calls == [], (young, killer.calls)
    old, killer = _end(rows=(_row(status_since=NOW - 900),))
    assert old.outcome == "sent" and len(killer.calls) == 1, (old, killer.calls)


def test_a_session_that_is_no_longer_idle_is_refused() -> None:
    """The row was drawn a minute ago; since then the person may have typed. Every state
    that is not idle, and an idle word with no stamp, is refused at the second reading."""
    cases = {
        "working": _row(status="busy", status_since=NOW - 30),
        "background": _row(status="busy", status_since=NOW - 4000),
        "waiting": _row(status="waiting"),
        "shell": _row(status="shell"),
        "at a limit": _row(hit_rate_limit=True),
        "out of credits": _row(latched_credits=True),
        "no stamp": _row(status_since=None),
        "no word": _row(status=""),
    }
    for why, row in cases.items():
        result, killer = _end(rows=(row,))
        assert (result.outcome, result.refusal) == ("refused", "not_idle"), (why, result)
        assert killer.calls == [], (why, killer.calls)


def test_a_session_that_asks_for_an_account_is_never_offered_nor_ended() -> None:
    """A session asking which account to use is waiting for the person, whatever its status
    word says: Claude Code can leave it ``idle`` with an old stamp while the account prompt is
    on screen. Ending it would quit a session the person is about to answer, so the room does
    not offer End (``asks for an account``) and the fresh check refuses it with that reason.
    The same row without the question is offered and ended, so the question is what holds it."""
    asking = _row(awaiting_account_choice=True)
    result, killer = _end(rows=(asking,))
    assert (result.outcome, result.refusal, killer.calls) == ("refused", "asking", []), (result, killer.calls)
    assert result.message == "It asks for an account and waits for you to pick one, so nothing was sent."
    assert session_end.log_line(result) == "session end: refused (asking)"
    assert control.END_NOTES["asking"] == "asks for an account"
    assert control.end_check("idle", NOW - 1000, now=NOW, helper=False, pid=PID, start_us=START_US,
                             proc_start=START_S, asking=True) == (False, "asks for an account")
    # A current Capacity reading that matched the process: the start the room offers is the table's.
    reading = SimpleNamespace(ok=True, stale=False, sampled_at=NOW, sessions=(
        SessionLoad(pid=PID, start_us=START_US, name="orbit-7c", footprint=600 * MIB),))
    (line,) = control.join_sessions((asking,), reading, None, account_of=lambda _s: "", now=NOW)
    assert (line.can_end, line.end_note) == (False, "asks for an account"), line
    (plain,) = control.join_sessions((_row(),), reading, None, account_of=lambda _s: "", now=NOW)
    assert (plain.can_end, plain.end_note) == (True, ""), "control: the same row without the question is offered"
    sent, killer = _end(rows=(_row(),))
    assert sent.outcome == "sent" and len(killer.calls) == 1, sent


# ---------------------------------------------------------------------------
# identity: the same process, a session root, this user's, not this process
# ---------------------------------------------------------------------------


def test_a_process_that_is_gone_is_refused() -> None:
    result, killer = _end(table=StaticTable({}))
    assert (result.refusal, killer.calls) == ("gone", []), result


def test_a_pid_now_held_by_another_process_is_refused_by_either_start() -> None:
    """A recycled pid is the trap: the table's start must be the identity's, and the
    registry's ``procStart`` must agree with it to within 2 s (SPEC 13.3)."""
    by_table, killer = _end(table=_table(start_us=START_US + 5_000_000))
    assert (by_table.refusal, killer.calls) == ("changed", []), by_table
    by_registry, killer = _end(rows=(_row(proc_start=START_S - 3.0),))
    assert (by_registry.refusal, killer.calls) == ("changed", []), by_registry
    within, killer = _end(rows=(_row(proc_start=START_S - 1.5),))
    assert within.outcome == "sent" and len(killer.calls) == 1, "1.5 s apart is the same process (13.3)"


def test_another_users_process_is_refused() -> None:
    for over in ({"uid": OTHER_UID}, {"ruid": OTHER_UID}):
        result, killer = _end(table=_table(**over))
        assert (result.refusal, killer.calls) == ("not_mine", []), (over, result)


def test_anything_but_a_persons_listed_session_root_is_refused() -> None:
    """A helper of another tool, a process the registry does not list, a record with no
    process start (nothing ties it to the process a signal reaches), two records for one
    pid, and this panel itself: none is a session a person may end from here."""
    cases = {
        "helper": (_row(entrypoint="sdk-cli"),),
        "not listed": (_row(pid=PID + 1),),
        "no start": (_row(proc_start=None),),
        "two records": (_row(), _row(name="orbit-8d")),
    }
    for why, rows in cases.items():
        result, killer = _end(rows=rows)
        assert (result.outcome, result.refusal) == ("refused", "not_a_session"), (why, result)
        assert killer.calls == [], why
    me = os.getpid()
    table = StaticTable({me: dict(ppid=1, uid=UID, ruid=UID, start_us=START_US)})
    result, killer = _end(rows=(_row(pid=me),), table=table, pid=me)
    assert (result.refusal, killer.calls) == ("not_a_session", []), result
    for pid, start in ((1, START_US), (0, START_US), (PID, 0), (True, START_US)):
        result, killer = _end(pid=pid, start_us=start)  # type: ignore[arg-type]
        assert (result.refusal, killer.calls) == ("not_a_session", []), (pid, start, result)


# ---------------------------------------------------------------------------
# the switch, the failures, the log
# ---------------------------------------------------------------------------


def test_with_no_killer_a_test_process_signals_nothing() -> None:
    """Under ``CC_USAGE_WIDGET_NO_REVEAL`` the default killer is never reached: the result
    is ``suppressed``. The default is replaced by a recorder here so a broken switch shows
    as a recorded call, not as a real signal."""
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL"), "the runner sets the switch"
    reached: list[tuple[int, int]] = []
    saved = session_end._os_kill
    session_end._os_kill = lambda pid, sig: reached.append((pid, sig))  # type: ignore[assignment]
    try:
        result = session_end.end(PID, START_US, sessions=(_row(),), table=_table(), now=NOW)
    finally:
        session_end._os_kill = saved  # type: ignore[assignment]
    assert result.outcome == "suppressed" and reached == [], (result, reached)


def test_failures_end_the_call_with_one_try_and_a_fixed_sentence() -> None:
    refused, killer = _end(killer=_Killer(ProcessLookupError(3, CANARY)))
    assert refused.outcome == "failed" and killer.calls == [(PID, int(signal.SIGTERM))], (refused, killer.calls)
    broken, killer = _end(killer=_Killer(ValueError(CANARY)))
    assert broken.outcome == "failed" and len(killer.calls) == 1, broken
    killer = _Killer()
    unread = session_end.end(PID, START_US, sessions=None, table=_table(), killer=killer, now=NOW)
    assert unread.outcome == "failed" and killer.calls == [], unread

    class Raising:
        def info(self, _pid: int) -> Any:
            raise RuntimeError(CANARY)

    raising, killer = _end(table=Raising())
    assert raising.outcome == "failed" and killer.calls == [], raising
    for result in (refused, broken, unread, raising):
        assert CANARY not in result.message, "an exception's text can carry a path"


def test_one_log_line_per_call_with_the_outcome_and_the_refusal_only() -> None:
    lines: list[str] = []
    _end(log=lines.append)
    _end(rows=(_row(status="busy", status_since=NOW - 30),), log=lines.append)
    _end(table=StaticTable({}), log=lines.append)
    assert lines == ["session end: sent", "session end: refused (not_idle)", "session end: refused (gone)"], lines
    text = "\n".join(lines)
    for secret in ("orbit", CANARY, str(PID), str(START_US), "0f0e0d0c"):
        assert secret not in text, secret


# ---------------------------------------------------------------------------
# the sheet's words
# ---------------------------------------------------------------------------


def test_the_sheet_says_what_it_ends_and_how_to_resume_with_no_path() -> None:
    """Built from the joined row: its name, how long it has been idle, its memory, that its
    conversation is saved and that ``claude --resume`` in its folder continues it. The row
    came from a registry record whose folder carries a canary: only the short name shows."""
    line = control.join_sessions((_row(status_since=NOW - 3 * 3600),), None, None,
                                 account_of=lambda _s: "", now=NOW)[0]
    line = dataclasses.replace(line, footprint=600 * MIB)
    title, body, button = session_end.sheet(line, at=NOW)
    assert title == "End orbit-7c?" and button == "End session", (title, button)
    assert "idle for 3 hours" in body and "600 MB" in body, body
    assert "conversation is saved" in body and "claude --resume" in body and "(orbit)" in body, body
    assert "forces nothing" in body, body
    text = title + body
    assert CANARY not in text and "/clients/" not in text and "0f0e0d0c" not in text, text
    unread = dataclasses.replace(line, footprint=None)
    _t, body, _b = session_end.sheet(unread, at=None)
    assert "memory was not read" in body and "0 MB" not in body, body
    assert not re.search(r"idle for \d", body), "with no clock the idle time is left out, not guessed"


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
