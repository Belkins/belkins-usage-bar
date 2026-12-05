"""The control room: every live Claude Code session joined with its account, today's
spend, its memory and its state, plus one answer to "can I start another session".

``SPEC-CAPACITY.md`` section 13 is the design record and the contract. This is an
engine module: standard library only, importable with ``claude_swap`` and ``rumps``
masked, and pure. Nothing here reads a clock or a file: ``now`` and every reading are
passed in, so the worker builds the model off the AppKit thread and every surface (the
Mac tab, the title, the native menus, the CLI, JSON) reads the one object it published
and computes no figure of its own.

What every caller may rely on:

* **Identity is (pid, process start).** Memory, CPU and the process count come from the
  Capacity session with the same pid whose ``start_us`` agrees with the registry's
  ``procStart`` to within :data:`START_TOLERANCE_SECONDS`. Otherwise they are ``None``
  and a surface draws a dash: a recycled pid never lends a stranger's memory to a row.
* **Spend is matched on the whole session id**, summed over every project key, and a
  missing row is ``None`` with a :data:`SPEND_NOTES` word, never ``$0``.
* **The account** of a pinned session is its slot's alias; of a default-login session
  the active account's alias. A pending pin (``mapped_slot``) is the next launch's
  account and only ever fills ``next_account``.
* **A memory figure is held.** Given the room drawn before, a row keeps the figure it
  drew until a fresh reading is :data:`MEMORY_HOLD` away, and rows are ordered by that
  drawn figure: the order and the numbers always agree, and jitter moves neither.
* **Unknown is never yes.** The verdict of :func:`start_another` is ``unknown`` when
  either half could not be read, and no figure is ever added across accounts.
* **Privacy.** The model holds no working directory, argv, environment value or branch:
  a place is :func:`~cc_usage_widget.capacity.place_for`'s short name, and
  :func:`to_json` is an allow-list.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, Sequence

from .capacity import (
    KIND_RESIDENT,
    STATE_CPU,
    STATE_CRITICAL,
    STATE_FEW_LEFT,
    STATE_HEAT,
    STATE_SWAPPING,
    WALL_AT,
    WALL_NEAR,
    fmt_size,
    place_for,
)
from .contracts import format_pct, local_day_key

SESSION_STATES = ("credits", "limit", "waiting", "working", "background", "shell", "idle", "")
SPEND_NOTES = ("", "helper", "off", "none_yet")
VERDICTS = ("yes", "tight", "no", "unknown")
REASONS = (
    "memory_critical",
    "quota_full",
    "swapping",
    "memory_wall",
    "no_headroom",
    "wall_near",
    "pressure_warning",
    "few_left",
    "heat",
    "cpu",
    "quota_switch",
    "quota_unknown",
    "machine_unknown",
    "machine_stale",
    "capacity_off",
)
BACKGROUND_AFTER_SECONDS = 300.0
"""A ``busy`` stamp older than this reads ``background``: a background shell keeps a
session ``busy`` for hours (measured 4 December)."""
STALE_INTERVALS = 3
"""A Capacity reading older than this many intervals is not shown as current."""
MEMORY_HOLD = 50 * 1024 * 1024
"""A row keeps the memory figure it drew until a fresh reading is this far from it or
further; rows are ordered by exactly that drawn figure, and :func:`display_key` reads it
unrounded. So the order and the numbers always agree, and jitter moves neither.

Measured on the live panel, 4 December: ordered in 100 MB steps with ties to the older,
the column read 810, 726, 609, 613, 468, 524, 470, 432, 450, 416, 258 MB, out of order by
up to 100 MB; ordered by the exact reading instead, two close rows would trade places with
every few megabytes. The hold is per (pid, process start), so a reused pid never inherits;
a reading that comes back unknown is drawn as unknown, never as the held figure. The
helpers' total is held the same way (:attr:`ControlRoom.helpers_footprint`)."""
DISPLAY_MEMORY_STEP = 100 * 1024 * 1024
"""Kept for readers that import it; it no longer rounds anything here. Memory is held
(:data:`MEMORY_HOLD`) rather than rounded, and :func:`display_key` reads the drawn figure
as it is. Spend is still rounded to :data:`DISPLAY_SPEND_STEP` and CPU to
:data:`DISPLAY_CPU_STEP`."""
FOOTPRINT_SORT_STEP = DISPLAY_MEMORY_STEP
"""Kept for readers that import it; the order no longer uses a step. Rows after the
needs-you groups are ordered by the drawn (held) footprint itself, largest first: in
100 MB steps the column read out of order inside a step (609 above 613 MB, 4 December),
and a floor beside the display's rounding swapped neighbours on jitter (review S9)."""

START_TOLERANCE_SECONDS = 2.0
"""How far Capacity's ``start_us`` and the registry's ``procStart`` (whole seconds, local
time) may differ for the two to describe the same process."""
DISPLAY_SPEND_STEP = 0.10
DISPLAY_CPU_STEP = 10.0

JSON_SCHEMA = "bswap.control/1"
START_SCHEMA = "bswap.start/1"

NOTE_MEMORY_UNKNOWN = "memory not read"
"""A room note: Capacity is off, failed or old, so no row has memory."""
NOTE_SPEND_OFF = "spend not counted"
"""A room note: the spend store is off or holds another day."""

END_IDLE_SECONDS = 900.0
"""A session may be ended once it has been ``idle`` this long (SPEC 15.6). Under it the
person may be reading the last answer and about to type."""

END_NOTES: Mapping[str, str] = {
    "helper": "a helper session",
    "credits": "out of credits",
    "limit": "at a limit",
    "waiting": "waiting for you",
    "working": "working",
    "background": "a background task runs",
    "shell": "a shell runs",
    "young": "idle for under 15 minutes",
    "unread": "not read",
    "process": "its process not read",
}
"""Why a row may not be ended, in plain words (:attr:`SessionLine.end_note`)."""

SAVER_APP_FLOOR = 4 * 1024 * 1024 * 1024
"""Another app is a memory saver from this footprint up (SPEC 15.7)."""

_WALL_NEAR = WALL_NEAR
_WALL_AT = WALL_AT
"""``capacity.WALL_NEAR`` and ``capacity.WALL_AT`` (SPEC 15.7): one source for both lines, so the
answer and the Capacity state cross them at the same share."""

_MIB = 1024 * 1024
_UNKNOWN_MACHINE = ("capacity_off", "machine_unknown", "machine_stale")
_MACHINE_NO = ("memory_critical", "swapping", "memory_wall", "no_headroom")
_MACHINE_TIGHT = ("wall_near", "pressure_warning", "few_left", "heat", "cpu")
_TIGHT_STATES = {STATE_FEW_LEFT: "few_left", STATE_HEAT: "heat", STATE_CPU: "cpu"}
_PRESSURE_HIGH = ("warning", "critical")
_PREFIX = "Start another: "


# ---------------------------------------------------------------------------
# The shapes (SPEC 13.2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionSpend:
    """One session's day, summed over every project key and model."""

    usd: Any
    """Notional dollars (a float), or ``None`` when no figure exists."""
    tokens: int = 0
    unpriced_tokens: int = 0
    """Tokens of a model with no price: the dollar figure is a lower bound (``$X+``)."""
    workflow_runs: int = 0


@dataclass(frozen=True)
class SpendToday:
    """The spend store's index of one local day, keyed by the FULL session id."""

    day: str
    by_session: Mapping[str, SessionSpend]


@dataclass(frozen=True)
class QuotaGate:
    """What the worker knows about quota, in the engine's words. A new unpinned session
    lands on the default login, so that is the account the gate is about."""

    default_alias: str = ""
    default_has_room: bool | None = None
    """``None``: the default login's binding window is not known."""
    rooms: tuple[int, int] | None = None
    """``(N, M)``: accounts with headroom out of the accounts the engine may use."""
    autoswitch: bool = False
    window: str = ""
    """The default login's binding window (``5h``, ``7d`` or a scoped one)."""
    pct: float | None = None
    next_reset: str = ""
    """The soonest reset among the full accounts, verbatim (``00:00``), or ``""``."""


@dataclass(frozen=True)
class SessionLine:
    """One live session as every surface draws it. No path, no argv, no environment."""

    pid: int
    start_us: int = 0
    session_id: str = ""
    name: str = ""
    place: str = ""
    slot: int | None = None
    account: str = ""
    pinned: bool = False
    next_account: str = ""
    status: str = ""
    """The registry's word, verbatim; ``""`` when it reported none."""
    state: str = ""
    """One of :data:`SESSION_STATES`; ``""`` means show :attr:`status` verbatim (a dash when empty)."""
    state_since: float | None = None
    helper: bool = False
    footprint: int | None = None
    cpu_pct: float | None = None
    procs: int | None = None
    usd: Any = None
    tokens: int | None = None
    unpriced_tokens: int = 0
    spend_note: str = ""
    workflow_runs: int = 0
    hit_rate_limit: bool = False
    latched_credits: bool = False
    org_shifted: bool = False
    can_end: bool = False
    """Whether the person may end it from the panel (SPEC 15.6): ``idle`` for at least
    :data:`END_IDLE_SECONDS`, not a helper, its identity known (pid, the registry's
    ``procStart`` and a process start read from the process table). Only an
    offer: :func:`cc_usage_widget.session_end.end` reads everything again before it acts."""
    end_note: str = ""
    """Why it may not be ended, one of :data:`END_NOTES`' words; ``""`` when it may."""


@dataclass(frozen=True)
class Saver:
    """One thing that would give memory back, the largest first (SPEC 15.7). A saver with
    no action is a fact the person acts on elsewhere."""

    key: str
    """``idle_sessions``, ``leftovers``, ``helpers``, ``app:<key>`` or ``system:<name>``."""
    title: str
    figure: str
    """Its memory through :func:`capacity.fmt_size`; ``""`` when it was not read."""
    bytes: int | None
    action: str = ""
    """``sessions`` (end idle sessions), ``stop_all`` (the leftovers' Stop), or ``""``."""


@dataclass(frozen=True)
class StartAnother:
    """The answer to "can I start another session". ``number`` is always the machine's
    headroom (sessions of the median size that fit), never a count of accounts."""

    verdict: str
    number: int | None = None
    reasons: tuple[str, ...] = ()
    sentence: str = ""
    schema: str = START_SCHEMA
    machine: str = ""
    """The machine half alone: ``yes``, ``tight``, ``no`` or ``unknown``. A reader that has no
    accounts (the CLI, an agent) can still act on this half."""
    quota: str = ""


@dataclass(frozen=True)
class ControlRoom:
    """The one object the worker publishes as ``UiSnapshot.control``."""

    built_at: float
    sessions: tuple[SessionLine, ...] = ()
    helpers: tuple[SessionLine, ...] = ()
    """``sdk`` entrypoints: never rows. Surfaces fold them into one line."""
    start: StartAnother = StartAnother("unknown")
    spend_day: str = ""
    notes: tuple[str, ...] = ()
    helpers_footprint: int | None = None
    """The helpers' memory as drawn: held like a row's (:data:`MEMORY_HOLD`), ``None`` when
    any helper's memory was not read. A room made by hand without it (a test, an older
    reader) falls back to the sum of its helper lines (:func:`helpers_memory`)."""
    savers: tuple[Saver, ...] = ()
    """What would give memory back, the largest first (SPEC 15.7). A figure that was not
    read is left out, never drawn as zero."""


# ---------------------------------------------------------------------------
# State and duration
# ---------------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def session_state(
    status: Any,
    since: Any,
    *,
    now: float,
    latched_credits: bool = False,
    hit_rate_limit: bool = False,
) -> str:
    """The first state that holds (SPEC 13.3). An empty status is never ``idle``: it is
    ``""``, and so is any word this module does not know, which a surface shows verbatim."""
    if latched_credits:
        return "credits"
    if hit_rate_limit:
        return "limit"
    word = str(status or "")
    if word == "waiting":
        return "waiting"
    if word == "busy":
        stamp = _finite(since)
        if stamp is None or now - stamp <= BACKGROUND_AFTER_SECONDS:
            return "working"
        return "background"
    if word in ("shell", "idle"):
        return word
    return ""


def duration_bucket(seconds: Any) -> str:
    """A duration in steps, so a row's text changes rarely: ``<5m``, ``5m+``, ``15m+``,
    ``30m+``, whole hours up to 48 (``3h``), then days (``4d``). No figure, no text."""
    value = _finite(seconds)
    if value is None or value < 0:
        return ""
    if value < 300:
        return "<5m"
    if value < 900:
        return "5m+"
    if value < 1800:
        return "15m+"
    if value < 3600:
        return "30m+"
    if value < 48 * 3600:
        return f"{int(value // 3600)}h"
    return f"{int(value // 86400)}d"


def end_check(
    state: str,
    since: Any,
    *,
    now: float,
    helper: bool,
    pid: Any,
    start_us: Any,
    proc_start: Any,
) -> tuple[bool, str]:
    """``(can_end, end_note)`` for one session (SPEC 15.6): the first reason for no that
    holds, in the words of :data:`END_NOTES`, else ``(True, "")``.

    A session may be ended only when its state is ``idle`` and has been for at least
    :data:`END_IDLE_SECONDS`, it is not a helper, and its identity is known: a pid above
    zero, the registry's own ``procStart``, and *start_us* read from the process table for
    the same pid (a matched Capacity load) that agrees with ``procStart`` to within
    :data:`START_TOLERANCE_SECONDS`. Without the registry's start nothing ties the row to
    the process a signal would reach, and a pid recycled since the record was written would
    be a stranger. Without a start read from the table there is nothing :func:`end` could
    match: ``procStart`` is whole seconds and the table's start is microseconds, so a start
    rebuilt from the registry would be refused as another process (review S2). That case
    is ``its process not read``. A state or a stamp that could not be read is ``not read``,
    never a yes. :func:`cc_usage_widget.session_end.end` asks the same question again, at
    the moment it would act."""
    if helper:
        return False, END_NOTES["helper"]
    note = {
        "credits": "credits",
        "limit": "limit",
        "waiting": "waiting",
        "working": "working",
        "background": "background",
        "shell": "shell",
    }.get(str(state or ""))
    if note is not None:
        return False, END_NOTES[note]
    if state != "idle":
        return False, END_NOTES["unread"]
    stamp = _finite(since)
    if stamp is None or now - stamp < 0:
        return False, END_NOTES["unread"]
    if now - stamp < END_IDLE_SECONDS:
        return False, END_NOTES["young"]
    for value in (pid, proc_start):
        number = _finite(value)
        if number is None or number <= 0:
            return False, END_NOTES["unread"]
    start = _finite(start_us)
    if start is None or start <= 0 or abs(start / 1_000_000.0 - float(proc_start)) > START_TOLERANCE_SECONDS:
        return False, END_NOTES["process"]
    return True, ""


# ---------------------------------------------------------------------------
# The join (SPEC 13.3)
# ---------------------------------------------------------------------------


def _load_for(row: Any, by_pid: Mapping[int, Any]) -> Any:
    """The Capacity session that is this registry row's process, or ``None``.

    The same pid is not enough: a session that ended can leave its pid to a stranger
    within the fleet's 60 s lag. With ``procStart`` known the two starts must agree
    to within :data:`START_TOLERANCE_SECONDS`; with it unknown the pid in this pass is
    all there is to go on (SPEC 13.3)."""
    load = by_pid.get(int(getattr(row, "pid", 0) or 0))
    if load is None:
        return None
    proc_start = _finite(getattr(row, "proc_start", None))
    if proc_start is None:
        return load
    start_us = _finite(getattr(load, "start_us", None))
    if start_us is None or start_us <= 0:
        return None
    if abs(start_us / 1_000_000.0 - proc_start) > START_TOLERANCE_SECONDS:
        return None
    return load


def _spend_for(row: Any, spend: SpendToday | None, *, helper: bool, today: str) -> tuple[Any, str]:
    """``(SessionSpend or None, spend_note)``. Matched on the whole id, never a prefix."""
    sid = str(getattr(row, "session_id", "") or "")
    entry = None
    usable = spend is not None and str(getattr(spend, "day", "")) == today
    if usable and sid:
        try:
            entry = spend.by_session.get(sid)  # type: ignore[union-attr]
        except Exception:
            entry = None
    if entry is not None:
        return entry, ""
    if helper:
        return None, "helper"
    if not usable:
        return None, "off"
    return None, "none_yet"


def _account(account_of: Callable[[int | None], str], slot: Any) -> str:
    if slot is None:
        return ""
    try:
        return str(account_of(int(slot)) or "")
    except Exception:
        return ""


def _line_for(
    row: Any,
    load: Any,
    spend: SpendToday | None,
    *,
    account_of: Callable[[int | None], str],
    now: float,
    today: str,
) -> SessionLine:
    entrypoint = str(getattr(row, "entrypoint", "") or "")
    helper = entrypoint.startswith("sdk")
    status = str(getattr(row, "status", "") or "")
    since = _finite(getattr(row, "status_since", None))
    latched = bool(getattr(row, "latched_credits", False))
    limited = bool(getattr(row, "hit_rate_limit", False))
    state = session_state(status, since, now=now, latched_credits=latched, hit_rate_limit=limited)
    slot = getattr(row, "slot", None)
    mapped = getattr(row, "mapped_slot", None)
    next_account = _account(account_of, mapped) if mapped is not None and mapped != slot else ""
    entry, note = _spend_for(row, spend, helper=helper, today=today)
    proc_start = _finite(getattr(row, "proc_start", None))
    if load is not None:
        start_us = int(getattr(load, "start_us", 0) or 0)
    elif proc_start is not None and proc_start > 0:
        start_us = int(round(proc_start * 1_000_000))
    else:
        start_us = 0
    place = place_for(str(getattr(row, "cwd", "") or "") or None)
    name = str(getattr(row, "name", "") or "") or place
    pid = int(getattr(row, "pid", 0) or 0)
    # Only a start read from the process table for this pid may be offered for an end: the
    # one rebuilt above from the registry's whole seconds would never match end()'s reading.
    can_end, end_note = end_check(
        state,
        since,
        now=now,
        helper=helper,
        pid=pid,
        start_us=start_us if load is not None else 0,
        proc_start=proc_start,
    )
    return SessionLine(
        pid=pid,
        start_us=start_us,
        session_id=str(getattr(row, "session_id", "") or ""),
        name=name,
        place=place,
        slot=None if slot is None else int(slot),
        account=_account(account_of, slot),
        pinned=bool(getattr(row, "pinned", False)),
        next_account=next_account,
        status=status,
        state=state,
        # A limit or a credits latch starts at the stop record's own time, which the
        # fleet keeps (``limit_since``); the status stamp is not when it began.
        state_since=_finite(getattr(row, "limit_since", None)) if state in ("credits", "limit") else since,
        helper=helper,
        footprint=None if load is None else int(getattr(load, "footprint", 0) or 0),
        cpu_pct=None if load is None else float(getattr(load, "cpu_pct", 0.0) or 0.0),
        procs=None if load is None else int(getattr(load, "procs", 0) or 0),
        usd=None if entry is None else entry.usd,
        tokens=None if entry is None else int(entry.tokens),
        unpriced_tokens=0 if entry is None else int(entry.unpriced_tokens),
        spend_note=note,
        workflow_runs=0 if entry is None else int(entry.workflow_runs),
        hit_rate_limit=limited,
        latched_credits=latched,
        org_shifted=bool(getattr(row, "org_shifted", False)),
        can_end=can_end,
        end_note=end_note,
    )


def _age_key(row: Any) -> float:
    """When the session started, for ties: the older one first. Unknown sorts last."""
    for name in ("proc_start", "started_at"):
        value = _finite(getattr(row, name, None))
        if value is not None and value > 0:
            return value
    return math.inf


def _sort_key(pair: tuple[Any, SessionLine]) -> tuple[Any, ...]:
    row, line = pair
    group = {"credits": 0, "limit": 1, "waiting": 2}.get(line.state, 3)
    if group == 2:
        since = line.state_since
        primary: tuple[Any, ...] = (since is None, since if since is not None else 0.0)
    elif group == 3:
        # The drawn figure itself: it is held (MEMORY_HOLD), so it moves only on a real
        # change, and the order can never disagree with the numbers in the column.
        drawn = line.footprint
        primary = (drawn is None, -drawn if drawn is not None else 0)
    else:
        primary = ()
    return (group, *primary, _age_key(row), line.pid)


def _held(fresh: int | None, before: int | None) -> int | None:
    """The figure to draw: *before* (what was drawn) while the fresh reading is less than
    :data:`MEMORY_HOLD` from it, else the fresh reading. What was not read is not drawn:
    an unknown fresh reading stays unknown, whatever was held."""
    if fresh is None or before is None:
        return fresh
    return before if abs(fresh - before) < MEMORY_HOLD else fresh


def _drawn_by_process(previous: Sequence[SessionLine] | None) -> dict[tuple[int, int], int]:
    """``(pid, start_us) -> footprint`` of the lines drawn before, known figures only."""
    out: dict[tuple[int, int], int] = {}
    for line in previous or ():
        if line.footprint is not None:
            out[(int(line.pid), int(line.start_us))] = int(line.footprint)
    return out


def _joined(
    rows: Sequence[Any],
    capacity: Any,
    spend: SpendToday | None,
    *,
    account_of: Callable[[int | None], str],
    now: float,
) -> list[tuple[Any, SessionLine]]:
    """``(row, line)`` for every fleet row, in fleet order, with the fresh readings."""
    by_pid: dict[int, Any] = {}
    if capacity is not None and getattr(capacity, "ok", False):
        for load in getattr(capacity, "sessions", ()) or ():
            by_pid[int(getattr(load, "pid", 0) or 0)] = load
    # The spend store's own day key (contracts), so the join cannot drift from attribution.
    today = local_day_key(now)
    return [
        (row, _line_for(row, _load_for(row, by_pid), spend, account_of=account_of, now=now, today=today))
        for row in rows or ()
    ]


def _hold_and_sort(
    pairs: Sequence[tuple[Any, SessionLine]], previous: Sequence[SessionLine] | None
) -> tuple[SessionLine, ...]:
    """Each line's memory held against the line drawn before for the same (pid, process
    start), then the order of SPEC 13.3 over the drawn figures."""
    drawn = _drawn_by_process(previous)
    held: list[tuple[Any, SessionLine]] = []
    for row, line in pairs:
        figure = _held(line.footprint, drawn.get((int(line.pid), int(line.start_us))))
        held.append((row, line if figure == line.footprint else replace(line, footprint=figure)))
    held.sort(key=_sort_key)
    return tuple(line for _row, line in held)


def join_sessions(
    rows: Sequence[Any],
    capacity: Any,
    spend: SpendToday | None,
    *,
    account_of: Callable[[int | None], str],
    now: float,
    previous: Sequence[SessionLine] | None = None,
) -> tuple[SessionLine, ...]:
    """Every fleet row as a :class:`SessionLine`, helpers included (``helper=True``), in
    the order of SPEC 13.3: credits and limit, then waiting (longest first), then by the
    drawn footprint, largest first, an unknown footprint last, ties to the older session.

    *capacity* is a reading the caller judged current (``None`` otherwise): memory is
    never drawn from an old or failed pass. *account_of* maps a slot to its alias.
    *previous* is the lines drawn before (``None``: draw the fresh readings): a line's
    memory stays what it drew until the fresh reading moves :data:`MEMORY_HOLD` or more
    away. CPU and the process count are not held."""
    return _hold_and_sort(_joined(rows, capacity, spend, account_of=account_of, now=now), previous)


# ---------------------------------------------------------------------------
# "Can I start another" (SPEC 13.4)
# ---------------------------------------------------------------------------


def _interval(settings: Mapping[str, Any] | None) -> float:
    try:
        value = float((settings or {}).get("capacity_interval_seconds", 10))
    except (TypeError, ValueError):
        value = 10.0
    return value if math.isfinite(value) and value > 0 else 10.0


def _capacity_on(settings: Mapping[str, Any] | None) -> bool:
    return bool((settings or {}).get("capacity_enabled", True))


def capacity_is_current(capacity: Any, *, now: float, interval: float, read_at: float | None = None) -> bool:
    """Whether a Capacity reading may be shown as current: there is one, it did not fail,
    and it is no older than :data:`STALE_INTERVALS` intervals.

    The monitor hands back the SAME snapshot while nothing a person can see changed (up
    to a minute), so ``sampled_at`` alone would call a quiet reading old. *read_at* is
    when the worker last had a pass answered; the newer of the two counts."""
    if capacity is None or not getattr(capacity, "ok", False) or getattr(capacity, "stale", False):
        return False
    sampled = _finite(getattr(capacity, "sampled_at", None))
    confirmed = _finite(read_at)
    stamps = [value for value in (sampled, confirmed) if value is not None]
    if not stamps:
        return False
    span = _finite(interval)
    if span is None or span <= 0:
        return False
    return now - max(stamps) <= STALE_INTERVALS * span


def _machine_half(
    capacity: Any, *, now: float, settings: Mapping[str, Any] | None, read_at: float | None
) -> tuple[str, str, int | None]:
    """``(half, reason, headroom)``: the first row of the SPEC 13.4 table that holds.
    The share of swap in use is not read: macOS sizes its swap files to what is in use,
    so it read about 95 % at every reading, the calm one included (SPEC 13.1)."""
    if not _capacity_on(settings):
        return "unknown", "capacity_off", None
    if capacity is None:
        # On, but not read yet (the panel's first second, before the first pass): the
        # machine has not been read. "Capacity is off" is only for the setting.
        return "unknown", "machine_unknown", None
    if not getattr(capacity, "ok", False) or getattr(capacity, "stale", False):
        return "unknown", "machine_unknown", None
    if not capacity_is_current(capacity, now=now, interval=_interval(settings), read_at=read_at):
        return "unknown", "machine_stale", None
    headroom = getattr(capacity, "headroom", None)
    state = str(getattr(capacity, "state", "") or "")
    wall = _wall_share(getattr(capacity, "machine", None))
    # The wall first: from WALL_AT the Capacity state is critical too (the memory lane makes it
    # so), and "compressed memory is at 93% of what macOS allows" says more than "memory is
    # critical". A critical state that the wall did not cause keeps its own reason.
    if wall is not None and wall >= _WALL_AT:
        return "no", "memory_wall", headroom
    if state == STATE_CRITICAL:
        return "no", "memory_critical", headroom
    if state == STATE_SWAPPING:
        return "no", "swapping", headroom
    if headroom is None:
        # A reading with no figure cannot say yes (unknown is never yes).
        return "unknown", "machine_unknown", None
    headroom = int(headroom)
    if headroom <= 0:
        return "no", "no_headroom", headroom
    if wall is not None and wall >= _WALL_NEAR:
        return "tight", "wall_near", headroom
    if _pressure_high(capacity):
        return "tight", "pressure_warning", headroom
    if state in _TIGHT_STATES:
        return "tight", _TIGHT_STATES[state], headroom
    return "yes", "", headroom


def _wall_share(machine: Any) -> float | None:
    """How full macOS's compressed-memory store is: ``wall_used / wall_limit`` (SPEC 15.1,
    15.7), or ``None`` when either counter was not read. macOS ends processes when that
    store runs out (4,259 of them on 4 December at 93.5 to 94.4 %), which no headroom figure
    sees coming. Read with ``getattr``: the counters are the memory lane's fields, and an
    unread counter changes nothing. The same figure as ``capacity.wall_share``, read with
    ``getattr`` so a machine made by hand without the two counters (an older reader, a test)
    reads as unknown instead of raising."""
    if machine is None:
        return None
    used = getattr(machine, "wall_used", None)
    limit = getattr(machine, "wall_limit", None)
    for value in (used, limit):
        if isinstance(value, bool) or not isinstance(value, int):
            return None
    if limit <= 0 or used < 0:
        return None
    return min(1.0, used / limit)


def _wall_pct(capacity: Any) -> int | None:
    """The share as a whole percent, rounded down: a store at 89.7 % is not called 90 %."""
    share = _wall_share(getattr(capacity, "machine", None))
    return None if share is None else int(math.floor(share * 100))


def _pressure_high(capacity: Any) -> bool:
    """Whether the kernel's memory pressure level is above normal now, or was within the
    engine's window.

    On a loaded Mac the level dips to normal for half a minute at a time (measured over
    one evening: seven changes an hour, the normal stretches 30 to 210 s long), so an
    answer read from this pass's level alone would say yes for those thirty seconds. The
    engine keeps the worst level of the last three minutes beside the headroom's lowest
    reading (``pressure_recent``); a reading without it (an older snapshot) falls back to
    this pass's level. A critical level that has not lasted long enough to raise the
    critical state is high too: it is never a yes."""
    machine = getattr(capacity, "machine", None)
    now_level = str(getattr(machine, "pressure", "") or "") if machine is not None else ""
    recent = str(getattr(capacity, "pressure_recent", "") or "")
    return now_level in _PRESSURE_HIGH or recent in _PRESSURE_HIGH


def _quota_half(quota: QuotaGate | None) -> tuple[str, str]:
    """``(half, reason)``. A reason with half ``yes`` is a note (auto-switch moves on)."""
    gate = quota or QuotaGate()
    rooms = gate.rooms
    if gate.default_has_room is None and rooms is None:
        return "unknown", "quota_unknown"
    if gate.default_has_room is not True and (rooms is None or rooms[0] <= 0):
        return "no", "quota_full"
    if gate.default_has_room is False and rooms is not None and rooms[0] > 0:
        return ("yes" if gate.autoswitch else "tight"), "quota_switch"
    return "yes", ""


def _alias(gate: QuotaGate) -> str:
    return gate.default_alias or "the default login"


def _rooms_text(gate: QuotaGate, noun: str = "") -> str:
    if gate.rooms is None:
        return ""
    have = "has" if gate.rooms[0] == 1 and noun else "have"
    words = f"{gate.rooms[0]} of {gate.rooms[1]}"
    return f"{words} {noun} {have} room" if noun else f"{words} have room"


def _tight_words(reason: str, number: int | None, wall: int | None = None) -> str:
    if reason == "wall_near":
        return f"tight, room for {number} but {_wall_words(wall)}"
    return {
        "pressure_warning": f"tight, +{number} by free memory but memory pressure is high",
        "few_left": f"tight, {number} more {'fits' if number == 1 else 'fit'}",
        "heat": f"tight, room for {number} but the Mac is running hot",
        "cpu": f"tight, room for {number} but the CPU is saturated",
    }[reason]


def _wall_words(wall: int | None) -> str:
    """``compressed memory is at 92% of what macOS allows``; the share was read whenever a
    wall reason is given, and a missing one says so rather than printing a number."""
    share = "an unread share" if wall is None else f"{wall}%"
    return f"compressed memory is at {share} of what macOS allows"


def _sentence(
    verdict: str,
    reasons: tuple[str, ...],
    number: int | None,
    machine: str,
    quota: str,
    gate: QuotaGate,
    wall: int | None = None,
) -> str:
    """The words every surface prints (SPEC 13.4's table, and 15.7's wall)."""
    first = reasons[0] if reasons else ""
    if verdict == "no":
        if first in _MACHINE_NO:
            body = {
                "memory_critical": "no, memory is critical",
                "swapping": "no, the Mac is swapping",
                "memory_wall": f"no, {_wall_words(wall)}, and macOS ends processes at the limit",
                "no_headroom": "no, no free memory for one more",
            }[first]
        elif gate.rooms is not None:
            body = f"no, {gate.rooms[0]} of {gate.rooms[1]} accounts have room"
        else:
            body = f"no, {_alias(gate)} is full"
        if first == "quota_full" and gate.next_reset:
            body += f" · next {gate.next_reset}"
        return _PREFIX + body
    if verdict == "unknown":
        machine_reason = next((r for r in reasons if r in _UNKNOWN_MACHINE), "")
        if machine_reason:
            body = "unknown, " + {
                "capacity_off": "Capacity is off",
                "machine_unknown": "machine not read",
                "machine_stale": "machine reading is old",
            }[machine_reason]
            if quota == "unknown":
                body += " · accounts not read"
            elif gate.rooms is not None:
                body += " · " + _rooms_text(gate, "accounts")
            return _PREFIX + body
        # Only the accounts are unknown (the CLI, or the panel before its first accounts
        # pass). The machine half was read, and saying what it found is more use than
        # "unknown": the verdict stays unknown, the sentence says which half it speaks for.
        tight_reason = next((r for r in reasons if r in _MACHINE_TIGHT), "")
        words = _tight_words(tight_reason, number, wall) if tight_reason else f"yes, room for {number}"
        return _PREFIX + f"by memory alone, {words} · accounts not read"
    if verdict == "tight":
        machine_reason = next((r for r in reasons if r in _MACHINE_TIGHT), "")
        switch = f"{_alias(gate)} is full, switch first ({_rooms_text(gate)})"
        if not machine_reason:
            return _PREFIX + f"tight, room for {number} · {switch}"
        body = _tight_words(machine_reason, number, wall)
        if quota == "tight":
            body += f" · {switch}"
        return _PREFIX + body
    body = f"yes, room for {number}"
    if "quota_switch" in reasons:
        body += f" · {_alias(gate)} is full, auto-switch moves on ({_rooms_text(gate)})"
    elif gate.default_alias and gate.window and gate.pct is not None:
        body += f" · {gate.default_alias} {gate.window} {format_pct(float(gate.pct))}"
    return _PREFIX + body


def start_another(
    capacity: Any,
    quota: QuotaGate | None,
    *,
    now: float,
    settings: Mapping[str, Any] | None,
    read_at: float | None = None,
) -> StartAnother:
    """The verdict of SPEC 13.4: ``no`` if either half says no; else ``unknown`` if either
    is unknown; else ``tight`` if either is tight; else ``yes``. Reasons are listed most
    binding first: ``memory_critical``, ``quota_full``, then the machine's, then the
    quota's. The number is the machine's headroom, shown only when the machine was read."""
    machine, machine_reason, headroom = _machine_half(capacity, now=now, settings=settings, read_at=read_at)
    quota_state, quota_reason = _quota_half(quota)
    halves = (machine, quota_state)
    if "no" in halves:
        verdict = "no"
    elif "unknown" in halves:
        verdict = "unknown"
    elif "tight" in halves:
        verdict = "tight"
    else:
        verdict = "yes"
    ordered: list[str] = []
    if machine_reason == "memory_critical":
        ordered.append(machine_reason)
    if quota_reason == "quota_full":
        ordered.append(quota_reason)
    if machine_reason and machine_reason != "memory_critical":
        ordered.append(machine_reason)
    if quota_reason and quota_reason != "quota_full":
        ordered.append(quota_reason)
    reasons = tuple(ordered)
    number = None if machine == "unknown" else headroom
    gate = quota or QuotaGate()
    return StartAnother(
        verdict=verdict,
        number=number,
        reasons=reasons,
        sentence=_sentence(verdict, reasons, number, machine, quota_state, gate,
                           _wall_pct(capacity) if machine_reason in ("memory_wall", "wall_near") else None),
        machine=machine,
        quota=quota_state,
    )


def sentence_tone(start: StartAnother | None) -> str:
    """The tone every surface gives the sentence: ``warn`` for tight, ``crit`` for no, and
    nothing for yes and for unknown. A yes is quiet on purpose: a calm answer needs no
    colour, and green in this menu is kept for one thing, a reset credit that can be used
    now. One exception to "nothing for unknown": when only the accounts are unread and the
    machine half is tight, the best the whole answer can be is tight, so the sentence warns."""
    if start is None:
        return ""
    verdict = str(start.verdict)
    if verdict == "unknown":
        return "warn" if start.machine == "tight" else ""
    return {"tight": "warn", "no": "crit"}.get(verdict, "")


def figure_tone(start: StartAnother | None) -> str:
    """The tone of the machine's figure where it stands alone (the ``+N`` of the title):
    the machine half's, so a full account never paints a number that means free memory.
    ``warn`` for tight, ``crit`` for no, nothing otherwise."""
    if start is None:
        return ""
    half = str(start.machine or start.verdict)
    return {"tight": "warn", "no": "crit"}.get(half, "")


def log_line(room: ControlRoom | None) -> str:
    """One line for the panel's log when the answer changes: the verdict, its reasons, the
    two halves and how many rows. Only words from this module's own lists and two counts:
    no name, no place, no id."""
    if room is None:
        return "control: no room"
    start = room.start

    def known(word: str) -> str:
        return word if word in VERDICTS else "?"

    reasons = ", ".join(reason for reason in start.reasons if reason in REASONS)
    sessions, helpers = len(room.sessions), len(room.helpers)
    return (
        f"control: start another {known(str(start.verdict))}"
        + (f" ({reasons})" if reasons else "")
        + f" · machine {known(str(start.machine))} · quota {known(str(start.quota))}"
        + f" · {sessions} session{'' if sessions == 1 else 's'}, {helpers} helper{'' if helpers == 1 else 's'}"
    )


def machine_current(room: ControlRoom | None) -> bool:
    """Whether a surface may draw the machine figure (the ``+N``, memory) as current:
    the room was built from a Capacity reading that was on, read, and young enough."""
    if room is None:
        return False
    return not any(reason in _UNKNOWN_MACHINE for reason in room.start.reasons)


# ---------------------------------------------------------------------------
# The room
# ---------------------------------------------------------------------------


def build(
    rows: Sequence[Any],
    capacity: Any,
    spend: SpendToday | None,
    quota: QuotaGate | None,
    *,
    account_of: Callable[[int | None], str],
    now: float,
    settings: Mapping[str, Any] | None,
    capacity_read_at: float | None = None,
    previous: ControlRoom | None = None,
) -> ControlRoom:
    """One :class:`ControlRoom` from the fleet rows, the latest Capacity reading, the
    day's spend index and the quota gate. Pure: *now* is passed in.

    *previous* is the room published before. The panel's worker passes it, so every
    memory figure (each row's, and the helpers' total) is held until a fresh reading
    moves :data:`MEMORY_HOLD` or more, and the order follows the drawn figures. The CLI
    passes none and so draws this pass's fresh readings."""
    current = _capacity_on(settings) and capacity_is_current(
        capacity, now=now, interval=_interval(settings), read_at=capacity_read_at
    )
    pairs = _joined(rows, capacity if current else None, spend, account_of=account_of, now=now)
    before: tuple[SessionLine, ...] = ()
    if previous is not None:
        before = tuple(previous.sessions) + tuple(previous.helpers)
    lines = _hold_and_sort(pairs, before)
    helpers = tuple(line for line in lines if line.helper)
    # The total is held against the total drawn before, from this pass's fresh figures
    # (holding a sum of held figures would let each helper's 49 MB add up).
    fresh_total = _helpers_footprint(tuple(line for _row, line in pairs if line.helper))
    drawn_total = _held(fresh_total, None if previous is None else helpers_memory(previous))
    sessions = tuple(line for line in lines if not line.helper)
    savers = build_savers(sessions, helpers, drawn_total, capacity if current else None)
    notes: list[str] = []
    if not current:
        notes.append(NOTE_MEMORY_UNKNOWN)
    if spend is None or str(getattr(spend, "day", "")) != local_day_key(now):
        notes.append(NOTE_SPEND_OFF)
    return ControlRoom(
        built_at=float(now),
        sessions=sessions,
        helpers=helpers,
        start=start_another(capacity, quota, now=now, settings=settings, read_at=capacity_read_at),
        spend_day="" if spend is None else str(getattr(spend, "day", "") or ""),
        notes=tuple(notes),
        helpers_footprint=drawn_total,
        savers=savers,
    )


def _count(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _size(value: Any) -> int | None:
    """A byte figure that was read, or ``None``. A bool, a text or a negative is not one."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def _saver(key: str, title: str, nbytes: int | None, action: str = "", *, partial: bool = False) -> Saver:
    figure = "" if nbytes is None else fmt_size(nbytes)
    if figure and partial:
        figure = f"at least {figure}"
    return Saver(key=key, title=title, figure=figure, bytes=nbytes, action=action)


def build_savers(
    sessions: Sequence[SessionLine],
    helpers: Sequence[SessionLine],
    helpers_footprint: int | None,
    capacity: Any,
) -> tuple[Saver, ...]:
    """What would give memory back (SPEC 15.7), the largest first.

    * ``idle_sessions``: the rows that may be ended, their count and their memory
      (``at least`` when one of them was not read); action ``sessions``.
    * ``leftovers``: the reading's leftovers, their count and summed trees; ``stop_all``.
    * ``helpers``: the helper sessions and their drawn memory; no action.
    * ``app:<key>``: each AI tool or other app holding :data:`SAVER_APP_FLOOR` or more.
    * ``system:<name>``: each row of the reading's ``system_big`` (root's and other users'
      processes); no action.

    *capacity* is a reading the caller judged current, else ``None``: nothing is drawn from
    an old or failed pass. A saver with no action and no figure says nothing and is left
    out; a figure that was not read is never drawn as zero."""
    out: list[Saver] = []
    idle = [line for line in sessions if line.can_end]
    if idle:
        known = [int(line.footprint) for line in idle if line.footprint is not None]
        total = sum(known) if known else None
        out.append(_saver("idle_sessions", _count(len(idle), "idle session", "idle sessions"), total,
                          "sessions", partial=bool(known) and len(known) < len(idle)))
    if capacity is not None:
        lefts = tuple(getattr(capacity, "leftovers", ()) or ())
        if lefts:
            sizes = [_size(getattr(left, "footprint", None)) for left in lefts]
            known_sizes = [size for size in sizes if size is not None]
            total = sum(known_sizes) if known_sizes else None
            out.append(_saver("leftovers", _count(len(lefts), "process left behind", "processes left behind"),
                              total, "stop_all", partial=bool(known_sizes) and len(known_sizes) < len(sizes)))
    if helpers and helpers_footprint is not None:
        out.append(_saver("helpers", _count(len(helpers), "helper session", "helper sessions"),
                          int(helpers_footprint)))
    if capacity is not None:
        seen: set[str] = set()
        groups = tuple(getattr(capacity, "tools", ()) or ()) + tuple(getattr(capacity, "other_apps", ()) or ())
        for group in groups:
            if str(getattr(group, "kind", "") or "") == KIND_RESIDENT:
                continue  # resident, not a footprint: system_big's own rows say it (13.10)
            size = _size(getattr(group, "footprint", None))
            key = str(getattr(group, "key", "") or "")
            if size is None or size < SAVER_APP_FLOOR or not key:
                continue
            key = "app:" + (key[4:] if key.startswith("app:") else key)
            if key in seen:
                continue
            seen.add(key)
            out.append(_saver(key, str(getattr(group, "label", "") or key[4:]), size))
        for row in tuple(getattr(capacity, "system_big", ()) or ()):
            name = str(getattr(row, "name", "") or "")
            size = _size(getattr(row, "footprint", None))
            if not name or size is None:
                continue
            out.append(_saver(f"system:{name}", name, size))
    out.sort(key=lambda saver: (saver.bytes is None, -(saver.bytes or 0)))
    return tuple(out)


def _step(value: Any, step: float) -> int | None:
    number = _finite(value)
    return None if number is None else int(round(number / step))


def _line_key(line: SessionLine, at: float) -> tuple[Any, ...]:
    since = line.state_since
    return (
        line.pid,
        line.start_us,
        line.session_id,
        line.name,
        line.place,
        line.account,
        line.pinned,
        line.next_account,
        line.status,
        line.state,
        duration_bucket(None if since is None else at - since),
        # As drawn, unrounded: it is held (MEMORY_HOLD), so it changes only on a real move
        # and there is no rounding edge for jitter to flap across.
        line.footprint,
        _step(line.cpu_pct, DISPLAY_CPU_STEP),
        line.procs,
        _step(line.usd, DISPLAY_SPEND_STEP),
        line.unpriced_tokens > 0,
        line.spend_note,
        line.workflow_runs,
        line.hit_rate_limit,
        line.latched_credits,
        line.org_shifted,
        line.can_end,
        line.end_note,
    )


def _helpers_footprint(helpers: Sequence[SessionLine]) -> int | None:
    """The helpers' memory, or ``None`` when any of it is unknown (never a partial sum
    drawn as the whole)."""
    if not helpers or any(line.footprint is None for line in helpers):
        return None
    return sum(int(line.footprint or 0) for line in helpers)


def helpers_memory(room: ControlRoom | None) -> int | None:
    """The helpers' memory as *room* draws it: its held :attr:`ControlRoom.helpers_footprint`,
    or, for a room made without one, the sum of its helper lines (``None`` when any is
    unknown). Every surface and :func:`display_key` read this one figure."""
    if room is None:
        return None
    if room.helpers_footprint is not None:
        return int(room.helpers_footprint)
    return _helpers_footprint(room.helpers)


def display_key(room: ControlRoom | None) -> tuple[Any, ...] | None:
    """Everything a person could see change: memory as drawn (held, :data:`MEMORY_HOLD`,
    so it moves only on a real change), spend rounded to $0.10, CPU to 10 points,
    durations to their steps. The worker swaps in a new room only when this changes, so
    jitter never rebuilds a menu."""
    if room is None:
        return None
    at = room.built_at
    return (
        (room.start.verdict, room.start.number, room.start.reasons, room.start.sentence),
        tuple(_line_key(line, at) for line in room.sessions),
        (len(room.helpers), helpers_memory(room)),
        room.spend_day,
        room.notes,
        # Savers to 100 MB: a leftover's or an app's raw footprint moves a few MB on most
        # passes, and the room drawn before (its figures included) is kept until a step passes.
        tuple((saver.key, saver.title, saver.action, saver.figure.startswith("at least"),
               _step(saver.bytes, DISPLAY_MEMORY_STEP)) for saver in room.savers),
    )


def clock_key(room: ControlRoom | None, *, now: float) -> tuple[Any, ...] | None:
    """What time alone changes in what *room* draws: each session row's state as
    :func:`session_state` gives it at *now*, and the words :func:`state_cell` draws for
    it at *now*. The worker compares it at the room's build time and at its own tick.

    Only what a person can see: a ``working`` row and a row with no word at all carry
    no duration, so their steps are no change; the helpers are drawn as a count and a
    memory figure only, so neither their state nor their age is here (review S1, S6,
    S8: each was a menu rebuild that changed nothing on screen)."""
    if room is None:
        return None
    out: list[tuple[Any, ...]] = []
    for line in room.sessions:
        since = line.state_since
        state = session_state(
            line.status,
            since,
            now=now,
            latched_credits=line.latched_credits,
            hit_rate_limit=line.hit_rate_limit,
        )
        out.append((line.pid, line.start_us, state, _state_words(state, line.status, since, now)))
    return tuple(out)


# ---------------------------------------------------------------------------
# JSON for agents (SPEC 13.3, last bullet): an allow-list
# ---------------------------------------------------------------------------


def _json_number(value: Any) -> float | int | None:
    number = _finite(value)
    if number is None:
        return None
    return int(number) if isinstance(value, int) else round(number, 2)


def _flags(line: SessionLine) -> list[str]:
    flags = []
    if line.latched_credits:
        flags.append("latched_credits")
    if line.hit_rate_limit:
        flags.append("hit_rate_limit")
    if line.org_shifted:
        flags.append("org_shifted")
    if line.unpriced_tokens > 0:
        flags.append("unpriced")
    return flags


def to_json(room: ControlRoom | None) -> dict[str, Any]:
    """``bswap.control/1``: built field by field from an allow-list, never from
    ``asdict``. A session id appears in full here and nowhere else."""
    if room is None:
        room = ControlRoom(built_at=0.0)
    start = room.start
    return {
        "schema": JSON_SCHEMA,
        "start_another": {
            "schema": START_SCHEMA,
            "verdict": str(start.verdict),
            "number": None if start.number is None else int(start.number),
            "reasons": [str(reason) for reason in start.reasons],
            "sentence": str(start.sentence),
            "machine": str(start.machine),
            "quota": str(start.quota),
        },
        "sessions": [
            {
                "name": str(line.name),
                "place": str(line.place),
                "account": str(line.account),
                "pinned": bool(line.pinned),
                "status": str(line.status),
                "state": str(line.state),
                "state_since": _json_number(line.state_since),
                "footprint": None if line.footprint is None else int(line.footprint),
                "cpu_pct": _json_number(line.cpu_pct),
                "procs": None if line.procs is None else int(line.procs),
                "spend": _json_number(line.usd),
                "spend_note": str(line.spend_note),
                "flags": _flags(line),
                "session_id": str(line.session_id),
                "can_end": bool(line.can_end),
            }
            for line in room.sessions
        ],
        "helpers": {
            "count": len(room.helpers),
            "footprint": helpers_memory(room),
        },
        "savers": [
            {
                "key": str(saver.key),
                "title": str(saver.title),
                "bytes": None if saver.bytes is None else int(saver.bytes),
                "action": str(saver.action),
            }
            for saver in room.savers
        ],
    }


# ---------------------------------------------------------------------------
# The words of a session row (SPEC 13.2: no surface computes its own)
# ---------------------------------------------------------------------------
#
# One spelling of every cell, so the tab, the native menus, the CLI and the TUI
# cannot word a session differently. Each takes a line of the published room
# and, where a duration shows, the room's own ``built_at``: none reads a clock,
# so a surface built on the UI thread says exactly what the worker published.

DASH = "—"
"""What a cell shows for a figure that was not read. Never ``0``."""

STATE_WORDS: Mapping[str, str] = {
    "credits": "out of credits",
    "limit": "at a limit",
    "waiting": "waiting",
    "working": "working",
    "background": "background",
    "shell": "shell",
    "idle": "idle",
}
SPEND_NOTE_WORDS: Mapping[str, str] = {
    "helper": "a helper session: its spend is not recorded",
    "off": NOTE_SPEND_OFF,
    "none_yet": "no spend recorded for it today yet",
}


def account_cell(line: SessionLine) -> str:
    """``#2``: the slot the session is on now. A dash when it is not known."""
    slot = line.slot
    return f"#{slot}" if isinstance(slot, int) and not isinstance(slot, bool) else DASH


def spend_cell(line: SessionLine) -> str:
    """``$12.40``; whole dollars from ``$100`` up; a trailing ``+`` when some tokens
    have no price; a dash when there is no row, and when every token is unpriced
    (a price that is not known is not ``$0.00``)."""
    usd = _finite(line.usd)
    if usd is None or usd < 0:
        return DASH
    if usd == 0 and line.unpriced_tokens > 0:
        return DASH
    text = f"${usd:,.0f}" if usd >= 100 else f"${usd:.2f}"
    return text + ("+" if line.unpriced_tokens > 0 else "")


def memory_cell(line: SessionLine) -> str:
    """The session tree's footprint through :func:`capacity.fmt_size`, or a dash."""
    return DASH if line.footprint is None else fmt_size(line.footprint)


def state_cell(line: SessionLine, *, at: float) -> str:
    """``waiting 15m+``, ``working``, ``background 30m+``, ``idle 3h``, ``at a limit 30m+``.

    The registry's own word when the state is none of ours, a dash when there is
    no word at all. ``working`` is at most five minutes old by its definition, so
    it carries no duration; a stop at a limit or on credits carries one when the
    stop record had a time, and the bare words when it had none. *at* is the
    room's ``built_at``."""
    return _state_words(line.state, line.status, line.state_since, at)


def _state_words(state: str, status: str, since: float | None, at: float) -> str:
    """:func:`state_cell`'s words for a state, a status and a stamp at *at*; one spelling
    shared with :func:`clock_key`, so the tick moves exactly when these words do."""
    word = STATE_WORDS.get(state) or str(status or "") or DASH
    if state == "working" or word == DASH:
        return word
    step = duration_bucket(None if since is None else at - since)
    return f"{word} {step}" if step else word


def row_tip(line: SessionLine, *, at: float) -> str:
    """Everything the one-line row leaves out, one fact per line. No path: a place
    is the folder's short name, exactly as the row has it."""
    out = [str(line.name or line.place or "session")]
    if line.account:
        out.append(f"account: {line.account} (pinned)" if line.pinned
                   else f"account: {line.account}, the default login (it follows every switch)")
    else:
        out.append("account: not known")
    if line.next_account:
        out.append(f"next launch in this folder: {line.next_account}")
    if line.place and line.place != line.name:
        out.append(f"folder: {line.place}")
    if line.footprint is None:
        out.append(NOTE_MEMORY_UNKNOWN)
    else:
        parts = [f"memory {fmt_size(line.footprint)}"]
        cpu = _finite(line.cpu_pct)
        if cpu is not None:
            parts.append(f"CPU {cpu:.0f}%")
        if line.procs is not None:
            parts.append(f"{int(line.procs)} process" + ("" if int(line.procs) == 1 else "es"))
        out.append(" · ".join(parts))
    spend = spend_cell(line)
    if spend != DASH:
        today = f"today: {spend}"
        if line.unpriced_tokens > 0:
            today += " (some tokens have no price yet)"
        if line.workflow_runs:
            today += f" · {int(line.workflow_runs)} workflow run" + ("" if int(line.workflow_runs) == 1 else "s")
        out.append(today + ", with its agents")
    else:
        out.append("spend: " + (SPEND_NOTE_WORDS.get(line.spend_note)
                                or ("its tokens have no price yet" if line.unpriced_tokens > 0 else "not known")))
    out.append("state: " + state_cell(line, at=at))
    if line.hit_rate_limit:
        out.append("it stopped at a usage limit")
    if line.latched_credits:
        out.append("it ran out of usage credits")
    if line.org_shifted:
        out.append("its transcript belongs to another organisation than its login")
    return "\n".join(out)


def sessions_heading(room: ControlRoom | None) -> str:
    """``Sessions · 9``; the helpers are not sessions and are not counted here."""
    return "Sessions" if room is None else f"Sessions · {len(room.sessions)}"


def helpers_line(room: ControlRoom | None) -> str:
    """``4 helper sessions · 585 MB · spend not recorded``, or nothing when there are none."""
    if room is None or not room.helpers:
        return ""
    count = len(room.helpers)
    total = helpers_memory(room)
    memory = NOTE_MEMORY_UNKNOWN if total is None else fmt_size(total)
    return f"{count} helper session{'' if count == 1 else 's'} · {memory} · spend not recorded"


def more_line(hidden: Sequence[SessionLine]) -> str:
    """``+5 more · 2.1 GB`` for the rows a surface folded away. With a hidden row whose
    memory was not read the sum is what is known, and says ``at least``."""
    rows = tuple(hidden)
    if not rows:
        return ""
    known = [int(line.footprint) for line in rows if line.footprint is not None]
    if not known:
        return f"+{len(rows)} more"
    total = fmt_size(sum(known))
    return f"+{len(rows)} more · " + (total if len(known) == len(rows) else f"at least {total}")


def row_cells(line: SessionLine, *, at: float) -> tuple[str, str, str, str, str]:
    """The row as its five cells, in the order every surface draws them:
    name, account, spend today, memory, state."""
    return (str(line.name or line.place or DASH), account_cell(line), spend_cell(line),
            memory_cell(line), state_cell(line, at=at))
