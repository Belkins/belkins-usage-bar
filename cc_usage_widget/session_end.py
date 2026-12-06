"""Ending an idle Claude Code session: ``SIGTERM`` to its root, once, after a fresh look.

The design record is ``SPEC-CAPACITY.md`` section 15.6, in the pattern of
:mod:`cc_usage_widget.capacity_stop` (section 12). Measured on this Mac before the build
(15.1): a throwaway interactive session sent ``SIGTERM`` was gone after 1.32 s with exit code
143, its two children within 3 s, its last screen printed its own resume command and its
transcript held every record, each line parsable. So an idle session's conversation survives
and ``claude --resume`` in its folder continues it.

What every caller may rely on:

* A session is addressed by ``(pid, process start in microseconds)``, never by a pid alone.
* Nothing here trusts the row a person clicked. :func:`end` reads the registry and the process
  table again, at the moment it acts, and refuses unless the process is the same one (its
  start agrees with the identity, and the registry's ``procStart`` agrees with it as in
  SPEC 13.3), it is a person's session root (a ``cli`` entrypoint, not a helper) of this user
  and not this process, and its state is still ``idle`` for :data:`control.END_IDLE_SECONDS`.
* It sends ``SIGTERM`` once. There is no second signal, no ``SIGKILL`` and no force path: a
  session that ignores the request keeps running, and the person ends it from its window.
* The killer is a parameter. With none given and ``CC_USAGE_WIDGET_NO_REVEAL`` set in this
  process's own environment, nothing is signalled and the outcome is ``suppressed``.
* One log line per call: the outcome and the refusal code. No name, no id, no folder.
"""

from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .control import END_IDLE_SECONDS, START_TOLERANCE_SECONDS, session_state

NO_REVEAL_ENV = "CC_USAGE_WIDGET_NO_REVEAL"

OUTCOME_SENT = "sent"
OUTCOME_REFUSED = "refused"
OUTCOME_SUPPRESSED = "suppressed"
OUTCOME_FAILED = "failed"
OUTCOMES = (OUTCOME_SENT, OUTCOME_REFUSED, OUTCOME_SUPPRESSED, OUTCOME_FAILED)

REFUSAL_GONE = "gone"
REFUSAL_CHANGED = "changed"
REFUSAL_NOT_A_SESSION = "not_a_session"
REFUSAL_NOT_IDLE = "not_idle"
REFUSAL_NOT_MINE = "not_mine"
REFUSAL_ASKING = "asking"
REFUSALS = ("", REFUSAL_GONE, REFUSAL_CHANGED, REFUSAL_NOT_A_SESSION, REFUSAL_NOT_IDLE, REFUSAL_NOT_MINE,
            REFUSAL_ASKING)

Killer = Callable[[int, int], None]
"""``killer(pid, signal_number)``; raises ``OSError`` when the system refuses."""

_SENTENCES = {
    REFUSAL_GONE: "It has already ended.",
    REFUSAL_CHANGED: "That process number now belongs to another process, so nothing was sent.",
    REFUSAL_NOT_A_SESSION: "It is not a session the panel can end from here.",
    REFUSAL_NOT_IDLE: "It is no longer idle for 15 minutes or more, so nothing was sent.",
    REFUSAL_NOT_MINE: "It belongs to another user.",
    REFUSAL_ASKING: "It asks for an account and waits for you to pick one, so nothing was sent.",
}
_MSG_SENT = "Asked to end. Its conversation is saved."
_MSG_SUPPRESSED = "Nothing was signalled: this is a test run."
_MSG_NOT_CHECKED = "The panel could not read the sessions again, so nothing was sent."
_MSG_SIGNAL_REFUSED = "The system refused the signal; it may have just ended."
_MSG_BROKE_OFF = "The panel could not finish, so nothing more was sent."
"""Fixed text on purpose: an exception's own message can carry a path (trap 2.9)."""


@dataclass(frozen=True)
class EndResult:
    """What one call did. Safe to log and to print: no name, no path, no id but the pair."""

    outcome: str
    refusal: str = ""
    pid: int = 0
    start_us: int = 0
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == OUTCOME_SENT


def refusal_sentence(code: str) -> str:
    """One sentence a person can read for a refusal code."""
    return _SENTENCES.get(code, "It may not be ended from here.")


def not_checked(pid: int, start_us: int) -> EndResult:
    """The failed result of an end whose fresh reading could not be made (the registry or
    the process table did not read, or the reading raised): nothing was sent. For a caller
    that does its own reads before :func:`end` and must end in a result too: the sentence
    has one home (review C4), as :func:`capacity_stop.could_not_finish`'s does."""
    return EndResult(OUTCOME_FAILED, "", _int(pid) or 0, _int(start_us) or 0, _MSG_NOT_CHECKED)


def log_line(result: EndResult) -> str:
    """``session end: refused (not_idle)``: the outcome and the refusal, nothing else."""
    outcome = result.outcome if result.outcome in OUTCOMES else "?"
    refusal = result.refusal if result.refusal in REFUSALS else "?"
    return f"session end: {outcome}" + (f" ({refusal})" if refusal else "")


def _os_kill(pid: int, sig: int) -> None:
    os.kill(pid, sig)


def _killer_or_none(killer: Killer | None) -> Killer | None:
    """The killer, or ``None`` when nothing may be signalled: no killer was given and this
    process runs under the test switch. Read from the real environment, with no override."""
    if killer is not None:
        return killer
    if os.environ.get(NO_REVEAL_ENV):
        return None
    return _os_kill


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _record_for(sessions: Iterable[Any], pid: int) -> Any:
    """The registry's record for *pid*, or ``None``. Two records for one pid are trusted
    for neither: the process can be only one of them."""
    found = [row for row in sessions if _int(getattr(row, "pid", None)) == pid]
    return found[0] if len(found) == 1 else None


def _judge(pid: int, start_us: int, sessions: Iterable[Any], table: Any, now: float) -> str:
    """The first refusal that holds, or ``""``. In this order: the process is gone, or
    another one holds the pid; it is not this user's; it is not a person's session root;
    it asks for an account (it waits for the person, whatever its status word and stamp
    say: :func:`control.end_check`'s ``asks for an account``); it is not idle for long
    enough."""
    info = table.info(pid)
    if info is None:
        return REFUSAL_GONE
    if _int(getattr(info, "start_us", None)) != start_us:
        return REFUSAL_CHANGED
    uid = os.getuid()
    if _int(getattr(info, "uid", None)) != uid or _int(getattr(info, "ruid", None)) != uid:
        return REFUSAL_NOT_MINE
    if pid == os.getpid():
        return REFUSAL_NOT_A_SESSION
    row = _record_for(sessions, pid)
    if row is None:
        return REFUSAL_NOT_A_SESSION
    if str(getattr(row, "entrypoint", "") or "").startswith("sdk"):
        return REFUSAL_NOT_A_SESSION  # a helper of another tool
    proc_start = _float(getattr(row, "proc_start", None))
    if proc_start is None or proc_start <= 0:
        return REFUSAL_NOT_A_SESSION  # nothing ties this record to the process a signal reaches
    if abs(start_us / 1_000_000.0 - proc_start) > START_TOLERANCE_SECONDS:
        return REFUSAL_CHANGED
    if bool(getattr(row, "awaiting_account_choice", False)):
        return REFUSAL_ASKING
    since = _float(getattr(row, "status_since", None))
    state = session_state(
        getattr(row, "status", ""),
        since,
        now=now,
        latched_credits=bool(getattr(row, "latched_credits", False)),
        hit_rate_limit=bool(getattr(row, "hit_rate_limit", False)),
    )
    if state != "idle" or since is None or now - since < END_IDLE_SECONDS:
        return REFUSAL_NOT_IDLE
    return ""


def end(
    pid: int,
    start_us: int,
    *,
    sessions: Iterable[Any] | None,
    table: Any,
    killer: Killer | None = None,
    log: Callable[[str], Any] | None = None,
    now: float | None = None,
) -> EndResult:
    """End one idle session: ``SIGTERM`` to its root, once, on a fresh reading.

    *sessions* is the registry read now (``fleet.SessionRow``-like rows: ``pid``,
    ``proc_start``, ``status``, ``status_since``, ``entrypoint`` and the two limit flags);
    ``None`` means it could not be read, and nothing is sent. *table* is a
    :class:`~cc_usage_widget.procs.ProcTable`. *now* is the wall clock (default: read it).
    Never raises: a reading or a killer that raises ends the call as ``failed`` with a fixed
    sentence."""
    result = _end(pid, start_us, sessions=sessions, table=table, killer=killer, now=now)
    if log is not None:
        try:
            log(log_line(result))
        except Exception:  # noqa: BLE001 - a log that fails must not undo the answer
            pass
    return result


def _end(
    pid: Any,
    start_us: Any,
    *,
    sessions: Iterable[Any] | None,
    table: Any,
    killer: Killer | None,
    now: float | None,
) -> EndResult:
    ident_pid, ident_start = _int(pid), _int(start_us)
    if ident_pid is None or ident_start is None or ident_pid <= 1 or ident_start <= 0:
        return EndResult(OUTCOME_REFUSED, REFUSAL_NOT_A_SESSION, 0, 0, refusal_sentence(REFUSAL_NOT_A_SESSION))
    if sessions is None or table is None:
        return not_checked(ident_pid, ident_start)
    at = float(time.time() if now is None else now)
    try:
        code = _judge(ident_pid, ident_start, tuple(sessions), table, at)
    except Exception:  # noqa: BLE001 - see the docstring
        return not_checked(ident_pid, ident_start)
    if code:
        return EndResult(OUTCOME_REFUSED, code, ident_pid, ident_start, refusal_sentence(code))
    use = _killer_or_none(killer)
    if use is None:
        return EndResult(OUTCOME_SUPPRESSED, "", ident_pid, ident_start, _MSG_SUPPRESSED)
    try:
        use(ident_pid, int(signal.SIGTERM))
    except OSError:
        return EndResult(OUTCOME_FAILED, "", ident_pid, ident_start, _MSG_SIGNAL_REFUSED)
    except Exception:  # noqa: BLE001 - a broken killer must not escape into the worker
        return EndResult(OUTCOME_FAILED, "", ident_pid, ident_start, _MSG_BROKE_OFF)
    return EndResult(OUTCOME_SENT, "", ident_pid, ident_start, _MSG_SENT)


# ---------------------------------------------------------------------------
# The words in front of it (the sheet, the CLI): one spelling for both
# ---------------------------------------------------------------------------

SHEET_NAME_CHARS = 48


def _name(line: Any) -> str:
    text = " ".join(str(getattr(line, "name", "") or getattr(line, "place", "") or "").split()) or "this session"
    if len(text) > SHEET_NAME_CHARS:
        text = text[: SHEET_NAME_CHARS - 1].rstrip() + "…"
    return text


def _idle_for(line: Any, at: float | None) -> str:
    """``for 3 hours``, ``for 40 minutes``; empty when the stamp or the clock is unknown."""
    since = _float(getattr(line, "state_since", None))
    if since is None or at is None or at < since:
        return ""
    seconds = at - since
    if seconds >= 2 * 3600:
        return f" for {int(seconds // 3600)} hours"
    minutes = int(seconds // 60)
    return f" for {minutes} minute{'' if minutes == 1 else 's'}"


def sheet(line: Any, *, at: float | None = None) -> tuple[str, str, str]:
    """``(title, body, button)`` for ending one session: its name, how long it has been
    idle, how much memory it holds, that its conversation is saved, and that
    ``claude --resume`` in its folder continues it. Built from the row alone: no path, no
    id, nothing read. *at* is the time the row was built at (the room's ``built_at``)."""
    from .capacity import fmt_size

    name = _name(line)
    footprint = getattr(line, "footprint", None)
    memory = (
        "Its memory was not read."
        if isinstance(footprint, bool) or not isinstance(footprint, int)
        else f"It holds {fmt_size(footprint)} of memory."
    )
    place = " ".join(str(getattr(line, "place", "") or "").split())
    folder = f"its folder ({place})" if place else "its folder"
    body = "\n\n".join(
        (
            f"{name} has been idle{_idle_for(line, at)}. {memory}",
            "Ending it asks Claude Code to quit, once, and forces nothing. Its conversation is "
            f"saved: run claude --resume in {folder} to continue it.",
        )
    )
    return f"End {name}?", body, "End session"
