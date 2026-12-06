"""What each session's MCP servers cost (SPEC-CAPACITY 19.1).

Every Claude Code session starts its own copy of each MCP server it is configured with, and
each copy holds memory for the life of the session whether or not a tool of it is called. This
module says how many copies run, what they hold, and how often the transcripts of today and
yesterday called them.
Pure and standard library only: it reads a :class:`~cc_usage_widget.capacity.CapacitySnapshot`
(each :class:`~cc_usage_widget.capacity.SessionLoad`'s ``kids``), the fleet's session rows (for
each root's session id) and the counts ``AttributionStore.mcp_calls_recent(now)`` gives (today and
yesterday together: X8 of the wave 7 fix round).

What every caller may rely on:

* A server is shown by its label (``capacity.label_for``) only: never an argv, a path or an
  environment value. No file of Claude Code's own configuration is read (it holds commands and
  secrets), so a server is recognised from the process tree alone.
* A figure that was not read is ``None`` and is drawn as a dash or the word unknown, never as
  zero: an unread footprint, and the calls of a server whose label names no tool prefix.
* Nothing here acts. The doctor's finding says what a server holds and where it can be switched
  off; the panel never edits Claude Code's configuration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .capacity import fmt_size

MCP_SCHEMA = "bswap.mcp/1"

STARTUP_WINDOW_SECONDS = 30.0
"""A child that began this soon after its session root and is still there runs for the whole
life of the session: Claude Code starts its MCP servers when the session starts (measured on
5 December 2026: every server began 0.5 to 7.4 s after its root, the first shell 13.4 s)."""

SHELLS = frozenset({"sh", "bash", "zsh", "fish", "dash", "ksh", "tcsh", "csh"})
"""What a Bash tool call or a hook runs under: a shell, never a server, however early it began."""

HELPERS = frozenset({"caffeinate", "git", "rg"})
"""Helpers Claude Code starts itself beside a session: ``caffeinate`` (the engine names it a
shared daemon), and ``git`` and ``rg``, which it runs directly and which can be caught in the
first seconds of a session."""

CLAUDE_CODE = "claude"
"""The label of a Claude Code process (``capacity.is_claude_code`` reads ``argv[0]``)."""

FINDING_MIN_SESSIONS = 3
"""The doctor speaks about a server only when this many sessions run it, and about idle sessions
only when this many sessions run servers at all."""

SWITCH_OFF = "A server can be switched off per project in Claude Code's own settings."


@dataclass(frozen=True)
class McpKind:
    """One label of MCP server across the live sessions."""

    label: str
    sessions: int
    """How many live sessions run at least one."""
    procs: int
    footprint: int | None
    """Those processes with their own children; ``None`` when any part could not be read."""
    called_sessions: int | None
    """In how many of :attr:`sessions` it was called since yesterday; ``None`` when unknown."""
    calls: int | None
    """Tool calls to it since yesterday; ``None`` when the label is not tied to a tool
    prefix, or the counts are off or incomplete."""
    text: str
    """The line as drawn: ``Python server.py · 10 sessions · 422 MB · called in 2 since yesterday``; always
    :attr:`names` + ``" · "`` + :attr:`figure`, or :attr:`names` alone when the figure is empty."""
    tip: str
    """One sentence."""
    names: str = ""
    """The words a narrow submenu may cut: the label and its sessions (``Python server.py · 10
    sessions``)."""
    figure: str = ""
    """The words a narrow submenu keeps whole: the memory (a dash when unread) and, when known,
    the calls (``422 MB · called in 2 since yesterday``). Unknown calls are no figure: the tip says why."""


@dataclass(frozen=True)
class McpCost:
    """Every MCP server kind of one Capacity pass."""

    built_at: float
    kinds: tuple[McpKind, ...] = ()
    """The largest footprint first; an unread footprint after every read one."""
    footprint: int | None = None
    """All of them; ``None`` when any kind's is unread."""
    sessions: int = 0
    """How many live sessions run at least one server."""
    sentence: str = ""
    """``MCP servers: 12 in 10 sessions hold 453 MB``; ``""`` when none runs."""
    schema: str = MCP_SCHEMA
    idle_sessions: int | None = None
    """Of the live sessions that run at least one server, how many made no MCP tool call at all
    since yesterday (any server, so no tie between a process and its calls is needed: E2 of the
    wave 7 join). ``None`` when today and yesterday are not both counted whole, or when a
    session that runs a server has no session id: either would make the count a guess."""
    idle_footprint: int | None = None
    """The memory of the servers of those idle sessions, with their children; ``None`` when the
    count is unknown or any of those servers' memory was not read."""


def _program(label: str) -> str:
    """The program word of a label, lower case, a login shell's leading ``-`` dropped."""
    first = label.split(" ", 1)[0] if label else ""
    return first.lstrip("-").lower()


def is_server(label: str, started_after: float | None, has_tty: bool | None = None) -> bool:
    """Whether one direct child of a session root is an MCP server (SPEC-CAPACITY 19.1): not a
    shell, not Claude Code, not a named helper, and either ``mcp`` is in its label or it began
    within :data:`STARTUP_WINDOW_SECONDS` of its root.

    ``has_tty`` is taken and not used: 19.1 asked for "no terminal", and on 5 December 2026 every
    server of the ten live sessions on the owner's Mac shared its session's terminal (stdio
    servers inherit it) while every Bash shell had none, so the condition would have dropped
    every server and kept nothing."""
    del has_tty
    program = _program(label)
    if not program or program in SHELLS or program == CLAUDE_CODE or program in HELPERS:
        return False
    if "mcp" in label.lower():
        return True
    return started_after is not None and 0.0 <= started_after <= STARTUP_WINDOW_SECONDS


def _tied(server: str, label: str) -> bool:
    """The server's name in the label, folded to lower case and standing as a word of its own
    (bounded by a character that is not a letter or a digit), so ``dia`` does not tie to
    ``node media-server``."""
    name = server.lower()
    if not name:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", label.lower()) is not None


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _size(footprint: int | None) -> str:
    return "—" if footprint is None else fmt_size(footprint)


def _session_ids(sessions: Sequence[Any] | None) -> dict[int, str]:
    """The fleet's session id of each root pid, where the fleet gives one."""
    out: dict[int, str] = {}
    for row in sessions or ():
        try:
            pid = int(getattr(row, "pid", 0) or 0)
        except (TypeError, ValueError):
            continue
        sid = getattr(row, "session_id", "")
        if pid > 0 and isinstance(sid, str) and sid.strip():
            out[pid] = sid.strip()
    return out


def build(
    capacity: Any,
    sessions: Sequence[Any] | None,
    calls: Mapping[str, Mapping[str, int]] | None,
    *,
    now: float,
) -> McpCost:
    """The MCP servers of one Capacity pass.

    *capacity* is a ``CapacitySnapshot`` (``None`` or a failed pass gives an empty cost);
    *sessions* the fleet's rows (``pid`` and ``session_id``); *calls* what
    ``AttributionStore.mcp_calls_recent(now)`` returns, ``{session id: {server: calls}}`` of
    today and yesterday, or ``None`` when the counts are off or do not cover both days whole."""
    if capacity is None or not getattr(capacity, "ok", False):
        return McpCost(built_at=float(now))
    ids = _session_ids(sessions)
    groups: dict[str, dict[str, Any]] = {}
    root_footprint: dict[int, int | None] = {}  # each server-running root: its servers' memory
    for load in getattr(capacity, "sessions", ()) or ():
        for kid in getattr(load, "kids", ()) or ():
            label, footprint, started_after, has_tty = kid
            if not is_server(label, started_after, has_tty):
                continue
            held = root_footprint.get(load.pid, 0)
            root_footprint[load.pid] = None if footprint is None or held is None else held + int(footprint)
            group = groups.setdefault(label, {"roots": [], "procs": 0, "footprint": 0})
            if load.pid not in group["roots"]:
                group["roots"].append(load.pid)
            group["procs"] += 1
            if footprint is None or group["footprint"] is None:
                group["footprint"] = None
            else:
                group["footprint"] += int(footprint)
    if not groups:
        return McpCost(built_at=float(now))

    servers = sorted({str(server) for per in (calls or {}).values() for server in per}) if calls is not None else []
    kinds: list[McpKind] = []
    for label, group in groups.items():
        roots: list[int] = group["roots"]
        count, procs, footprint = len(roots), int(group["procs"]), group["footprint"]
        called: int | None = None
        total: int | None = None
        matched = [server for server in servers if _tied(server, label)]
        if calls is None:
            tip = (
                "Its tool calls are not known: cost by project is off, or the transcripts of "
                "today and yesterday have not all been counted yet."
            )
        elif len(matched) != 1:
            tip = (
                "Its tool calls cannot be counted: no MCP tool called since yesterday carries a server "
                "name found in this label."
                if not matched
                else "Its tool calls cannot be counted: more than one MCP server name fits this label."
            )
        else:
            server = matched[0]
            total = sum(int((per or {}).get(server, 0) or 0) for per in calls.values())
            if all(root in ids for root in roots):
                called = sum(1 for root in roots if int((calls.get(ids[root]) or {}).get(server, 0) or 0) > 0)
                tip = (
                    f"Tools of {server} were called {_plural(total, 'time')} since yesterday, in "
                    f"{called} of the {_plural(count, 'session')} that run this server."
                )
            else:
                tip = (
                    f"Tools of {server} were called {_plural(total, 'time')} since yesterday; some sessions "
                    "that run this server have no known session id, so how many called it is unknown."
                )
        names = f"{label} · {_plural(count, 'session')}"
        if total is None:
            figure = _size(footprint)
        elif called is None:
            figure = f"{_size(footprint)} · {_plural(total, 'call')} since yesterday"
        else:
            figure = f"{_size(footprint)} · called in {called} since yesterday"
        text = f"{names} · {figure}" if figure else names
        kinds.append(McpKind(label, count, procs, footprint, called, total, text, tip, names, figure))
    kinds.sort(key=lambda k: (k.footprint is None, -(k.footprint or 0), k.label))
    roots_all = {root for group in groups.values() for root in group["roots"]}
    procs_all = sum(k.procs for k in kinds)
    footprint_all: int | None = None if any(k.footprint is None for k in kinds) else sum(k.footprint or 0 for k in kinds)
    held = "an unknown amount" if footprint_all is None else fmt_size(footprint_all)
    sentence = f"MCP servers: {procs_all} in {_plural(len(roots_all), 'session')} hold {held}"
    idle_sessions, idle_footprint = _idle(root_footprint, ids, calls)
    return McpCost(
        built_at=float(now),
        kinds=tuple(kinds),
        footprint=footprint_all,
        sessions=len(roots_all),
        sentence=sentence,
        idle_sessions=idle_sessions,
        idle_footprint=idle_footprint,
    )


def _idle(
    root_footprint: Mapping[int, int | None],
    ids: Mapping[int, str],
    calls: Mapping[str, Mapping[str, int]] | None,
) -> tuple[int | None, int | None]:
    """``(idle sessions, their servers' memory)`` over the roots that run a server; see
    :attr:`McpCost.idle_sessions`. A session made a call when any server's count for its session
    id is above zero: the server need not be tied to a process."""
    if calls is None or any(root not in ids for root in root_footprint):
        return None, None
    idle = [root for root in root_footprint
            if not any(int(count or 0) > 0 for count in (calls.get(ids[root]) or {}).values())]
    held = [root_footprint[root] for root in idle]
    footprint = None if any(value is None for value in held) else sum(int(value or 0) for value in held)
    return len(idle), footprint


def to_json(cost: McpCost | None) -> dict[str, Any] | None:
    """The cost for ``--json`` and ``room.json``, by an allow-list of fields (never ``asdict``,
    so a field added later is not published until it is named here)."""
    if cost is None:
        return None
    return {
        "schema": cost.schema,
        "built_at": cost.built_at,
        "sessions": cost.sessions,
        "footprint": cost.footprint,
        "sentence": cost.sentence,
        "idle_sessions": cost.idle_sessions,
        "idle_footprint": cost.idle_footprint,
        "kinds": [
            {
                "label": kind.label,
                "sessions": kind.sessions,
                "procs": kind.procs,
                "footprint": kind.footprint,
                "called_sessions": kind.called_sessions,
                "calls": kind.calls,
                "text": kind.text,
                "tip": kind.tip,
            }
            for kind in cost.kinds
        ],
    }


def doctor_finding(cost: McpCost | None) -> str:
    """One sentence for ``bswap doctor``, or ``""``. No action is offered.

    First the finding that needs no tie (E2 of the wave 7 join): when at least
    :data:`FINDING_MIN_SESSIONS` sessions run servers and at least half of them made no MCP call
    since yesterday, it says how many and, when read, what their servers hold. Else the per-kind finding: a
    tied kind that runs in :data:`FINDING_MIN_SESSIONS` or more sessions and was called in fewer
    than half of them (the one holding the most memory, when several do). An unknown count never
    fires either: an unknown is not a "not called"."""
    if cost is None:
        return ""
    idle = cost.idle_sessions
    if idle is not None and cost.sessions >= FINDING_MIN_SESSIONS and idle * 2 >= cost.sessions:
        held = "" if cost.idle_footprint is None else f"; those hold about {fmt_size(cost.idle_footprint)}"
        return (f"MCP servers: {idle} of the {cost.sessions} sessions that run them called none "
                f"since yesterday{held}. {SWITCH_OFF}")
    found = [
        kind
        for kind in cost.kinds
        if kind.sessions >= FINDING_MIN_SESSIONS
        and kind.called_sessions is not None
        and kind.called_sessions * 2 < kind.sessions
    ]
    if not found:
        return ""
    kind = max(found, key=lambda k: (k.footprint or 0, k.sessions))
    held = "an unknown amount of memory" if kind.footprint is None else fmt_size(kind.footprint)
    return (
        f"MCP server {kind.label} runs in {kind.sessions} sessions and holds {held}, but was called "
        f"in {kind.called_sessions} of them since yesterday: it can be switched off per project in Claude "
        "Code's own settings."
    )
