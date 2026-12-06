"""Capacity: stopping a leftover. The only code in this repository that signals another process.

The design record is ``SPEC-CAPACITY.md`` sections 4.10 and 12: *the guard is the feature*.
This module holds everything a stop needs that is not a verdict: the token a person types, the
sentence for each refusal, and the two actions. The verdict itself (may this identity be
stopped, and why) belongs to the engine, :meth:`cc_usage_widget.capacity.CapacityEngine.judge`.

What every caller may rely on:

* A process is addressed by ``(pid, start time in microseconds)`` and never by a pid alone
  (trap 2.2). A token is ``<pid>.<start_us>``.
* Nothing here keeps a verdict. :func:`stop` and :func:`force_stop` call *judge* at the moment
  they act, after the person has answered, and refuse on anything but ``stoppable``.
* A stop sends ``SIGTERM`` to the root only. It never escalates by itself.
* A force stop is a second, separately confirmed action. It sends ``SIGKILL`` to the tree the
  fresh verdict names, the leaves first and the root last, and re-reads each member's identity
  before its signal. Nothing here signals a process group, pid 0 or pid 1, ever.
* The killer is a parameter, and the real one is not a public name. With no killer given and
  ``CC_USAGE_WIDGET_NO_REVEAL`` set in the process's own environment, nothing is signalled and
  the result says so. Every test file sets that variable, and a fixture's pids are invented
  numbers that a real process may hold, so no test can reach a real process (SPEC 4.10).
* No argv, no path and no environment value appears in a result, a sentence or a log line
  (trap 2.9): only the label and the evidence the verdict carries.
"""

from __future__ import annotations

import os
import re
import signal
from dataclasses import dataclass
from typing import Callable

from .capacity import (
    REFUSAL_APP_MAIN,
    REFUSAL_CHANGED,
    REFUSAL_GONE,
    REFUSAL_HAS_PARENT,
    REFUSAL_IN_USE_BELOW,
    REFUSAL_LAUNCHD_JOB,
    REFUSAL_NOT_DEV_TOOL,
    REFUSAL_NOT_MINE,
    REFUSAL_ORIGIN_UNREAD,
    REFUSAL_PANEL,
    REFUSAL_PID1,
    REFUSAL_SESSION_ROOT,
    REFUSAL_SHARED_DAEMON,
    REFUSAL_TERMINAL,
    Verdict,
)

NO_REVEAL_ENV = "CC_USAGE_WIDGET_NO_REVEAL"

OUTCOME_SENT = "sent"
"""The signal was delivered."""
OUTCOME_REFUSED = "refused"
"""Nothing was signalled; ``refusal`` says why."""
OUTCOME_SUPPRESSED = "suppressed"
"""Everything was allowed, and no killer was given in a test run, so nothing was signalled."""
OUTCOME_FAILED = "failed"
"""The system refused the signal (the process ended in between, or it is not ours to signal)."""

Killer = Callable[[int, int], None]
"""``killer(pid, signal_number)``; raises ``OSError`` when the system refuses."""

Judge = Callable[[int, int], Verdict]
"""``judge(pid, start_us)``: the engine's fresh verdict for one identity."""

Identity = Callable[[int], "int | None"]
"""``identity(pid)``: the start time in microseconds of whatever holds *pid* now, or ``None``."""

_TOKEN = re.compile(r"^([0-9]{1,10})\.([0-9]{1,20})$", re.ASCII)


@dataclass(frozen=True)
class StopResult:
    """What one action did. Safe to log and to print: it carries no argv and no path."""

    outcome: str
    pid: int
    start_us: int
    label: str = ""
    refusal: str = ""
    """A :data:`cc_usage_widget.capacity.REFUSALS` code when ``outcome`` is ``refused``."""
    signalled: tuple[tuple[int, int], ...] = ()
    """The identities a signal was sent to, in the order it was sent."""
    skipped: tuple[tuple[int, int], ...] = ()
    """Members of a force stop that were not signalled because they had ended or changed."""
    message: str = ""
    """One sentence for a person."""

    @property
    def ok(self) -> bool:
        return self.outcome == OUTCOME_SENT


def format_token(pid: int, start_us: int) -> str:
    return f"{int(pid)}.{int(start_us)}"


def parse_token(text: str) -> tuple[int, int] | None:
    """``<pid>.<start_us>`` as two positive integers, or ``None``. A bare pid is refused on
    purpose: without the start time there is no identity to compare (SPEC 4.10)."""
    match = _TOKEN.match(str(text or "").strip())
    if not match:
        return None
    pid, start_us = int(match.group(1)), int(match.group(2))
    if pid <= 0 or start_us <= 0:
        return None
    return pid, start_us


_REFUSAL_SENTENCES = {
    REFUSAL_GONE: "It has already ended.",
    REFUSAL_CHANGED: "That process number now belongs to another process, so nothing was stopped.",
    REFUSAL_NOT_MINE: "It belongs to another user.",
    REFUSAL_PID1: "That is the system itself.",
    REFUSAL_PANEL: "That is this panel, or part of it.",
    REFUSAL_SESSION_ROOT: "It is a live Claude Code session: end it from its own window.",
    REFUSAL_LAUNCHD_JOB: "It is a background job the system keeps running, not a leftover.",
    REFUSAL_TERMINAL: "It still belongs to an open terminal.",
    REFUSAL_SHARED_DAEMON: "It is a shared helper that other work may be using.",
    REFUSAL_APP_MAIN: "It is an app: quit it from the app.",
    REFUSAL_HAS_PARENT: "Its parent is still running, so it is not a leftover.",
    REFUSAL_NOT_DEV_TOOL: "It is not a developer tool the panel knows how to judge.",
    REFUSAL_ORIGIN_UNREAD: (
        "Its origin could not be read: it may be a background job the system keeps running, "
        "so it is not offered."
    ),
    REFUSAL_IN_USE_BELOW: (
        "Something under it is still in use (a live Claude Code session, a terminal or a shared helper), "
        "so it is not a leftover."
    ),
}


def refusal_sentence(code: str) -> str:
    """One sentence a person can read for a refusal code; a plain fallback for an unknown one."""
    return _REFUSAL_SENTENCES.get(code, "It may not be stopped from here.")


def _os_kill(pid: int, sig: int) -> None:
    os.kill(pid, sig)


def _killer_or_none(killer: Killer | None) -> Killer | None:
    """The killer to use, or ``None`` when nothing may be signalled: no killer was given and
    this process runs with :data:`NO_REVEAL_ENV` set. Read from the real environment on
    purpose, with no parameter to override it."""
    if killer is not None:
        return killer
    if os.environ.get(NO_REVEAL_ENV):
        return None
    return _os_kill


def _send(killer: Killer, pid: int, sig: int) -> None:
    """The one place a signal leaves from. A pid of 1 or below never does: 0 and negative
    numbers address process groups, and 1 is launchd."""
    if int(pid) <= 1:
        raise OSError("refused: not a single ordinary process")
    killer(int(pid), int(sig))


_MSG_SUPPRESSED = "Nothing was signalled: this is a test run."
_MSG_SENT = "Asked to stop."
_MSG_FORCED = "Force stopped."
_MSG_NOTHING_LEFT = "Nothing was left to stop."
_MSG_SIGNAL_REFUSED = "The system refused the signal; it may have just ended."
_MSG_NOT_CHECKED = "The panel could not check it again, so nothing was stopped."
_MSG_BROKE_OFF = "The panel could not finish, so it stopped signalling."
"""The sentences of a failure. Fixed text on purpose: an exception's own message can carry a
path or an argv (trap 2.9), so none is ever copied into a result."""


def could_not_finish(pid: int, start_us: int, label: str = "") -> StopResult:
    """The result of an action that broke off for a reason nobody may be shown (an exception
    whose text could carry a path or an argv). For a caller that wraps :func:`stop` and
    :func:`force_stop` and must end in a result too: the sentence has one home."""
    return _failed(int(pid), int(start_us), _MSG_BROKE_OFF, str(label or ""))


def _refused(pid: int, start_us: int, verdict: Verdict) -> StopResult:
    return StopResult(
        OUTCOME_REFUSED,
        int(pid),
        int(start_us),
        label=str(verdict.label or ""),
        refusal=str(verdict.refusal or ""),
        message=refusal_sentence(str(verdict.refusal or "")),
    )


def _failed(pid: int, start_us: int, message: str, label: str = "", **more: object) -> StopResult:
    return StopResult(OUTCOME_FAILED, pid, start_us, label=label, message=message, **more)  # type: ignore[arg-type]


def _as_identity(pid: object, start_us: object) -> tuple[int, int] | None:
    """Two integers, or ``None``. A bool is not a pid."""
    if isinstance(pid, bool) or isinstance(start_us, bool):
        return None
    try:
        return int(pid), int(start_us)  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return None


def _fresh_verdict(pid: int, start_us: int, judge: Judge) -> Verdict | None:
    """The verdict taken now, or ``None`` when there is none to trust: the judge raised, or
    answered for another identity (a verdict for a different pid or start time says nothing
    about the process the person chose). Any exception: an action must end in a result."""
    try:
        verdict = judge(pid, start_us)
    except Exception:  # noqa: BLE001 - see the docstring
        return None
    if not isinstance(verdict, Verdict):
        return None
    if (verdict.pid, verdict.start_us) != (pid, start_us):
        return None
    return verdict


def _identity_of(judge: Judge, identity: Identity | None) -> Identity | None:
    """The identity reader for a plain Stop: the one given, else the ``identity`` of the object
    whose bound ``judge`` was given (:class:`cc_usage_widget.capacity.CapacityEngine` and the
    monitor both have one), else ``None``: a judge with no owner to ask (a test's lambda)."""
    if identity is not None:
        return identity
    owner = getattr(judge, "__self__", None)
    found = getattr(owner, "identity", None) if owner is not None else None
    return found if callable(found) else None


def stop(
    pid: int,
    start_us: int,
    *,
    judge: Judge,
    killer: Killer | None = None,
    identity: Identity | None = None,
) -> StopResult:
    """Ask one leftover to quit: ``SIGTERM`` to the root only, and only on a fresh verdict.

    The verdict is taken here, now, after the person has answered (trap 2.2): anything but
    ``stoppable`` is refused with the verdict's code and its sentence. A root of 1 or below
    is refused as ``pid1`` whatever the verdict says. Nothing escalates: a process that
    ignores the request is offered "Force stop" by the menu, a second, separate action.

    The judge checks the start time before it asks launchd for its jobs, which may take up to
    two seconds, so the pid can pass to another process inside the verdict itself (the wave-5
    second reading, F2). The root's start is therefore read again through *identity*, as
    Force stop does for every member, immediately before the signal, with nothing in between:
    another start is refused as ``changed``, no process as ``gone``. *identity* defaults to the
    ``identity`` of the object a bound *judge* belongs to; a judge with no such owner is not
    read again.

    Never raises. A judge, an identity read or a killer that raises ends the action as
    ``failed`` with a fixed sentence that names no path and no argv."""
    ident = _as_identity(pid, start_us)
    if ident is None:
        return _failed(0, 0, _MSG_NOT_CHECKED)
    pid, start_us = ident
    verdict = _fresh_verdict(pid, start_us, judge)
    if verdict is None:
        return _failed(pid, start_us, _MSG_NOT_CHECKED)
    label = str(verdict.label or "")
    if not verdict.stoppable:
        return _refused(pid, start_us, verdict)
    if pid <= 1:
        return _refused(pid, start_us, Verdict(pid, start_us, refusal=REFUSAL_PID1, label=label))
    use = _killer_or_none(killer)
    if use is None:
        return StopResult(OUTCOME_SUPPRESSED, pid, start_us, label=label, message=_MSG_SUPPRESSED)
    read_again = _identity_of(judge, identity)
    if read_again is not None:
        try:
            now_start = read_again(pid)
        except Exception:  # noqa: BLE001 - see the docstring
            return _failed(pid, start_us, _MSG_BROKE_OFF, label)
        if now_start is None:
            return _refused(pid, start_us, Verdict(pid, start_us, refusal=REFUSAL_GONE, label=label))
        if isinstance(now_start, bool) or now_start != start_us:
            return _refused(pid, start_us, Verdict(pid, start_us, refusal=REFUSAL_CHANGED, label=label))
    try:
        _send(use, pid, signal.SIGTERM)
    except OSError:
        return _failed(pid, start_us, _MSG_SIGNAL_REFUSED, label)
    except Exception:  # noqa: BLE001 - a broken killer must not escape into the worker
        return _failed(pid, start_us, _MSG_BROKE_OFF, label)
    return StopResult(OUTCOME_SENT, pid, start_us, label=label, signalled=((pid, start_us),), message=_MSG_SENT)


def force_stop(
    pid: int,
    start_us: int,
    *,
    judge: Judge,
    identity: Identity,
    killer: Killer | None = None,
) -> StopResult:
    """End one leftover and its children at once: ``SIGKILL`` to the tree a fresh verdict
    names, the last member first and the root last.

    ``Verdict.members`` lists the root first and every child after its parent, so the reverse
    order is leaves first: a parent never sees a child die and starts another in its place.
    Each member's identity is read again through *identity* immediately before its own signal;
    one that has ended, or whose pid now belongs to another process, is skipped and the rest
    go on. A member of 1 or below is skipped and never signalled. A verdict whose tree does
    not start at the root asked for is not trusted at all.

    ``sent`` when at least one member was signalled. Never raises: a judge, an identity read
    or a killer that raises (anything but the killer's own ``OSError``, which means that one
    process ended or is not ours) ends the action as ``failed`` and nothing further is
    signalled for it."""
    ident = _as_identity(pid, start_us)
    if ident is None:
        return _failed(0, 0, _MSG_NOT_CHECKED)
    pid, start_us = ident
    verdict = _fresh_verdict(pid, start_us, judge)
    if verdict is None:
        return _failed(pid, start_us, _MSG_NOT_CHECKED)
    label = str(verdict.label or "")
    if not verdict.stoppable:
        return _refused(pid, start_us, verdict)
    if pid <= 1:
        return _refused(pid, start_us, Verdict(pid, start_us, refusal=REFUSAL_PID1, label=label))
    members: list[tuple[int, int]] = []
    try:
        for member_pid, member_start in verdict.members:
            member = _as_identity(member_pid, member_start)
            if member is None:
                return _failed(pid, start_us, _MSG_NOT_CHECKED, label)
            if member not in members:
                members.append(member)
    except (TypeError, ValueError):
        return _failed(pid, start_us, _MSG_NOT_CHECKED, label)
    if not members or members[0] != (pid, start_us):
        return _failed(pid, start_us, _MSG_NOT_CHECKED, label)
    use = _killer_or_none(killer)
    if use is None:
        return StopResult(OUTCOME_SUPPRESSED, pid, start_us, label=label, message=_MSG_SUPPRESSED)
    signalled: list[tuple[int, int]] = []
    skipped: list[tuple[int, int]] = []

    def done(outcome: str, message: str) -> StopResult:
        return StopResult(outcome, pid, start_us, label=label, signalled=tuple(signalled),
                          skipped=tuple(skipped), message=message)

    for member in reversed(members):
        if member[0] <= 1:
            skipped.append(member)
            continue
        try:
            now_start = identity(member[0])
        except Exception:  # noqa: BLE001 - see the docstring
            return done(OUTCOME_FAILED, _MSG_BROKE_OFF)
        if isinstance(now_start, bool) or now_start != member[1]:
            skipped.append(member)
            continue
        try:
            _send(use, member[0], signal.SIGKILL)
        except OSError:
            skipped.append(member)
            continue
        except Exception:  # noqa: BLE001 - a broken killer must not escape into the worker
            return done(OUTCOME_FAILED, _MSG_BROKE_OFF)
        signalled.append(member)
    if signalled:
        return done(OUTCOME_SENT, _MSG_FORCED)
    return done(OUTCOME_FAILED, _MSG_NOTHING_LEFT)
