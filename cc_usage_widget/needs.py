"""What needs the person: one answer to "which session needs me" (``SPEC-CAPACITY.md`` 17.1).

An engine module: standard library only (plus the package's own engine modules), importable
with ``claude_swap`` and ``rumps`` masked, and pure. Nothing here reads a clock, a file or a
process: the control room, the fleet rows, the account rows and ``now`` are passed in, the
worker builds one :class:`NeedsYou` after each control room, and every surface (the Belkins
widget, the native menus, the CLI, JSON) prints the words made here and composes none.

The limit rule lives here, once. A session stopped at a usage limit belongs to an account
(:func:`limit_slot`); that account can serve it again when pinned admission admits it
(:func:`limit_owner`, which asks :func:`accounts.pinned_admission_rejection`, the gate
``bswap claude N`` and ``bswap handoff`` launch through); and its reset clock is the one
:func:`reset_clock` picks. ``bswap sessions`` and ``bswap handoff`` print their "resume on
owner after reset" line from the same two functions, so the panel and the command line can
never give two answers for one session.

Privacy as a row's: a name and a place as the rows draw them, an account's alias, clocks.
No path, no session id, no branch reaches ``words``, ``tip``, ``sentence`` or :func:`to_json`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping, Sequence

from .accounts import (
    DEFAULT_PINNED_ADMISSION_MAX_PCT,
    DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN,
    _hours_until_reset_label,
    _row_window_expired,
    pinned_admission_rejection,
)
from .control import QUOTA_STALE_FLOOR_SECONDS, duration_bucket, safe_name

NEEDS_SCHEMA = "bswap.needs/1"
KINDS = ("asking", "waiting", "open", "credits", "blocked")
"""Every kind, in the order every surface lists them."""
NOW_KINDS = ("asking", "waiting", "open", "credits")
"""What the count and the badge count: the person can act on these now."""
WHYS = ("", "owner_unknown", "usage_unread", "noted")
"""Why a stopped session is ``blocked`` without a clock: unknown is never open (rule 5)."""

WORDS: Mapping[str, str] = {
    "asking": "account?",
    "waiting": "waiting",
    "open": "can go on",
    "credits": "no credits",
    "blocked": "blocked",
}
"""The short form a row's right cell draws, at most ten characters: it must fit 54 pt at
the widget's caption size. :func:`_words` makes two of them more exact where it can."""

WORDS_MAX = 10


def _words(kind: str, since: float | None, until: str, *, at: float) -> str:
    """An item's short words. A wait says how long (``15m+``), as the row's cell did before this
    answer existed: which session has waited longest is what the person scans the column for.
    A stop its account cannot lift yet says until when (``till 23:00``) where the clock fits;
    a longer label (a weekday and a time) keeps the word and leaves the clock to the tip.
    Never more than :data:`WORDS_MAX` characters, and never a guess: an unread start or an
    unknown clock gives the plain word."""
    if kind == "waiting" and since is not None:
        bucket = duration_bucket(at - since)
        if bucket:
            return bucket
    if kind == "blocked" and until:
        till = f"till {until}"
        if len(till) <= WORDS_MAX:
            return till
    return WORDS[kind]

SENTENCE_WORDS: Mapping[str, str] = {
    "asking": "asks for an account",
    "waiting": "waiting",
    "open": "can continue",
    "credits": "out of credits",
}

DEFAULT_MAX_PCT = DEFAULT_PINNED_ADMISSION_MAX_PCT
"""Pinned admission's ceiling when no setting is passed: the ``bswap`` commands' own default,
the one constant in :mod:`cc_usage_widget.accounts` (a typed copy here could drift from it)."""
DEFAULT_MIN_ETA_MIN = DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN


# ---------------------------------------------------------------------------
# The shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NeedItem:
    """One session that needs the person, or is stopped and cannot go on yet."""

    kind: str
    pid: int
    start_us: int
    name: str
    place: str
    account: str
    """The alias of the account the item is about, ``""`` when not known."""
    since: float | None
    """When it began: the state's stamp for ``waiting``, the stop record's for a limit or
    credits; ``None`` when not read."""
    until: str
    """``blocked`` only: the account's reset clock, verbatim; ``""`` when not known."""
    why: str
    """``""``, ``owner_unknown``, ``usage_unread`` or ``noted``."""
    words: str
    tip: str


@dataclass(frozen=True)
class NeedsYou:
    """The one object the worker publishes as ``UiSnapshot.needs``."""

    built_at: float
    items: tuple[NeedItem, ...] = ()
    count: int = 0
    """Items of :data:`NOW_KINDS`."""
    blocked: int = 0
    sentence: str = ""
    """``""`` when there is no item."""
    schema: str = NEEDS_SCHEMA


@dataclass(frozen=True)
class LimitOwner:
    """The answer for a session stopped at a limit: whose account, can it serve now, and when
    it resets. ``rejection`` is pinned admission's own reason (``None``: admitted); ``why``
    names what could not be known, which is never open."""

    slot: int | None
    alias: str = ""
    rejection: str | None = None
    why: str = ""
    window: str = ""
    """The window whose reset is shown: ``Fable``, ``7d``, ``5h``, or ``""``."""
    until: str = ""
    """That window's reset label, verbatim; ``""`` when not known."""

    @property
    def serves_now(self) -> bool:
        """Open: the account is known, read, carries no note, and admission admits it."""
        return not self.why and self.rejection is None


# ---------------------------------------------------------------------------
# The limit rule (one spelling: the CLI and :func:`build` both call these)
# ---------------------------------------------------------------------------


def _int_slot(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return int(value)


def limit_slot(session: Any, *, org_owner: bool = False) -> int | None:
    """The account a stopped session spends (SPEC-CAPACITY 17.1 rule 4): the transcript's own
    account (``owner_account_slot``), else the slot it runs on. The needs answer's words mean
    that typing continue in that session works, and that spends its own account, never another
    one of its organisation.

    *org_owner* puts the organisation's owner slot (``owner_slot``) between the two: ``bswap
    handoff`` resolves a matched session's owner that way for its recovery commands, as it did
    before this answer existed."""
    names = ("owner_account_slot", "owner_slot", "slot") if org_owner else ("owner_account_slot", "slot")
    for name in names:
        slot = _int_slot(getattr(session, name, None))
        if slot:
            return slot
    return None


def fable_pct_and_reset(row: Any) -> tuple[float | None, str | None]:
    """``(fable_used_pct, fable_reset_label)`` for an account row; the reset falls back to the
    weekly window's when the row names no Fable reset."""
    fable_pct: float | None = None
    for name, pct in getattr(row, "scoped_windows", ()) or ():
        if pct is not None and str(name).strip().lower().startswith("fable"):
            fable_pct = float(pct)
            break
    fable_reset: str | None = None
    for name, label in getattr(row, "scoped_resets_at", ()) or ():
        if label and str(name).strip().lower().startswith("fable"):
            fable_reset = str(label)
            break
    if fable_reset is None:
        fable_reset = getattr(row, "seven_day_resets_at", None)
    return fable_pct, fable_reset


def reset_clock(row: Any, *, max_pct: float = DEFAULT_MAX_PCT) -> tuple[str, str]:
    """``(window, label)``: the reset a stopped session waits for on *row*. Fable when it is
    the full window (at the admission ceiling, or above the weekly figure), else the weekly
    window, else the five-hour one, each only while not already past; ``("", "")`` when none
    is known. The label is verbatim, never recomputed."""
    if row is None:
        return "", ""
    fable_pct, fable_reset = fable_pct_and_reset(row)
    if (
        fable_pct is not None
        and fable_reset
        and not _row_window_expired(row, "Fable")
        and (fable_pct >= max_pct or fable_pct >= float(getattr(row, "seven_day_pct", None) or 0.0))
    ):
        return "Fable", str(fable_reset)
    seven = getattr(row, "seven_day_resets_at", None)
    if seven and not _row_window_expired(row, "seven_day"):
        return "7d", str(seven)
    five = getattr(row, "five_hour_resets_at", None)
    if five and not _row_window_expired(row, "five_hour"):
        return "5h", str(five)
    if fable_reset:
        return "", str(fable_reset)
    return "", ""


def _usage_unread(row: Any) -> bool:
    """No figure was read at all, or the read is older than the answers' own floor
    (:data:`control.QUOTA_STALE_FLOOR_SECONDS`, fifteen minutes). Not the menu's five-minute
    mark (``usage_is_stale``), which only says to show the age: the account runtime reads
    about every five minutes, so that mark is set for part of every ordinary cycle, and an
    item judged by it turned from can go on to blocked and back every few minutes.

    One window alone is a read, not half of one: an account's usage arrives as one answer, and
    which windows it holds is the plan's shape. Measured on the build Mac on 5 Dec 2026: the
    active account's answer held a seven-day and a scoped window and no five-hour one. A rule
    that asked for both figures (tried after the second read of wave 5) would have called every
    session stopped on such an account blocked for good."""
    age = _finite(getattr(row, "usage_age_seconds", None))
    if age is not None and age > QUOTA_STALE_FLOOR_SECONDS:
        return True
    if getattr(row, "five_hour_pct", None) is not None or getattr(row, "seven_day_pct", None) is not None:
        return False
    return not any(pct is not None for _name, pct in getattr(row, "scoped_windows", ()) or ())


def read_before_stop(row: Any, stop: float | None, *, at: float) -> bool:
    """Whether *row*'s figures were read before a stop at *stop* (epoch seconds), so they cannot
    say the stop has cleared. *at* is when the account rows were published: a row's
    ``usage_age_seconds`` is its age then. ``False`` when the stop's time is not known (the rule
    stays as it was); ``True`` when the reading's time is not known, since unknown is never open."""
    if stop is None:
        return False
    age = _finite(getattr(row, "usage_age_seconds", None))
    if age is None:
        return True
    return at - age < stop


def limit_owner(
    row: Any,
    *,
    slot: int | None = None,
    notes: Mapping[int, str] | None = None,
    fleet_rows: Iterable[Any] | None = None,
    fable_guard: bool = True,
    max_pct: float = DEFAULT_MAX_PCT,
    min_eta_min: float = DEFAULT_MIN_ETA_MIN,
    burn_eta_min: float | None = None,
    ignore_scoped: bool = False,
) -> LimitOwner:
    """Whether the account *row* can serve a session stopped at a limit now, and its reset.

    ``rejection`` is :func:`accounts.pinned_admission_rejection` with exactly the arguments
    ``bswap claude N`` admits a pinned launch with (*notes* are claude-swap's sentinels, the
    panel's ``account_notes``). Rule 5 on top: a row that is missing (``owner_unknown``),
    carries a note (``noted``) or whose usage was not read (``usage_unread``) is never open,
    whatever admission would say of its last-good figures."""
    window, until = reset_clock(row, max_pct=max_pct)
    if row is None:
        return LimitOwner(slot=slot, why="owner_unknown", rejection="slot unavailable")
    own = _int_slot(getattr(row, "slot", None))
    rows = None if fleet_rows is None else list(fleet_rows)
    rejection = pinned_admission_rejection(
        row,
        sentinels=notes or {},
        fleet_rows=rows,
        fable_guard=fable_guard,
        max_pct=max_pct,
        min_eta_min=min_eta_min,
        burn_eta_min=burn_eta_min,
        ignore_scoped=ignore_scoped,
    )
    if (notes and own in notes) or str(getattr(row, "attention_note", "") or ""):
        why = "noted"
    elif _usage_unread(row):
        why = "usage_unread"
    else:
        why = ""
    return LimitOwner(slot=own if own is not None else slot, alias=str(getattr(row, "alias", "") or ""),
                      rejection=rejection, why=why, window=window, until=until)


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _tip(kind: str, name: str, alias: str, why: str, until: str, window: str, *, since_stop: bool = False) -> str:
    who = name or "This session"
    acct = alias or "its account"
    if kind == "asking":
        return f"{who} asks which account to use and cannot go on until you pick one."
    if kind == "waiting":
        return f"{who} is waiting for your answer."
    if kind == "credits":
        return f"{who} ran out of usage credits on {acct} and cannot go on there."
    if kind == "open":
        return f"{who} stopped at a usage limit and {acct} can serve it again: resume it there."
    if why == "owner_unknown":
        return f"{who} stopped at a usage limit, and the account it belongs to is not known."
    if why == "usage_unread" and since_stop:
        return f"{who} stopped at a usage limit, and {acct}'s usage was not read since the stop, so it is not called open."
    if why == "usage_unread":
        return f"{who} stopped at a usage limit, and {acct}'s usage was not read, so it is not called open."
    if why == "noted":
        return f"{who} stopped at a usage limit, and {acct} carries a note, so it is not called open."
    if until:
        span = f"its {window} window resets" if window else "it resets"
        return f"{who} stopped at a usage limit; {acct} cannot serve it yet, and {span} {until}."
    return f"{who} stopped at a usage limit; {acct} cannot serve it yet, and when it resets is not known."


def _order_key(item: NeedItem) -> tuple[Any, ...]:
    since = item.since
    return (KINDS.index(item.kind), since is None, since if since is not None else 0.0, item.name, item.pid)


def _soonest(items: Sequence[NeedItem], now: float) -> str:
    """The soonest known clock among *items*; a label that cannot be placed in time is used
    only when no other is known."""
    best: tuple[float, str] | None = None
    fallback = ""
    for item in items:
        if not item.until:
            continue
        hours = None
        try:
            hours = _hours_until_reset_label(item.until, now)
        except Exception:
            hours = None
        if hours is None or not math.isfinite(hours):
            fallback = fallback or item.until
            continue
        if best is None or hours < best[0]:
            best = (hours, item.until)
    return best[1] if best is not None else fallback


def sentence(items: Sequence[NeedItem], *, now: float) -> str:
    """Rule 7: ``3 need you: 1 asks for an account, 2 waiting · 1 blocked until 23:00``;
    ``Nothing needs you now · 2 blocked`` with nothing to act on; ``""`` with no item."""
    if not items:
        return ""
    counts = {kind: sum(1 for item in items if item.kind == kind) for kind in KINDS}
    count = sum(counts[kind] for kind in NOW_KINDS)
    if count:
        parts = ", ".join(f"{counts[kind]} {SENTENCE_WORDS[kind]}" for kind in NOW_KINDS if counts[kind])
        head = f"{count} {'needs' if count == 1 else 'need'} you: {parts}"
    else:
        head = "Nothing needs you now"
    blocked = [item for item in items if item.kind == "blocked"]
    if blocked:
        clock = _soonest(blocked, now)
        head += f" · {len(blocked)} blocked" + (f" until {clock}" if clock else "")
    return head


def build(
    room: Any,
    rows: Sequence[Any],
    accounts: Sequence[Any],
    *,
    models: Sequence[str] = (),
    notes: Mapping[int, str] | None = None,
    now: float,
    settings: Mapping[str, Any] | None = None,
    burn_eta: Mapping[int, float] | None = None,
    accounts_at: float | None = None,
) -> NeedsYou:
    """One :class:`NeedsYou` from the control room, the fleet rows it was built from and the
    Claude account rows. Pure: *now* is passed in.

    *models* are the scoped windows the engine is bypassing fleet-wide (the snapshot's
    ``scoped_fallback_models``): while any is, admission reads 5h and 7d alone, as the CLI's
    ``scoped_fallback_active`` does. *notes* are the per-slot notes (``account_notes``).
    *settings* gives admission's ceiling and the Fable Guard (the command line's defaults
    when absent); *burn_eta* the Fable burn ETA in minutes per slot, where it is known.
    *accounts_at* is when *accounts* were read (the snapshot's ``accounts_at``; *now* when not
    given): an account read before a session's stop (the fleet row's ``limit_since``) is
    ``usage_unread`` until a reading after the stop arrives."""
    lines = tuple(getattr(room, "sessions", ()) or ()) if room is not None else ()
    by_key: dict[tuple[int, str], Any] = {}
    by_pid: dict[int, Any] = {}
    for row in rows or ():
        pid = int(getattr(row, "pid", 0) or 0)
        by_key[(pid, str(getattr(row, "session_id", "") or ""))] = row
        by_pid.setdefault(pid, row)
    accts = {int(getattr(a, "slot", 0) or 0): a for a in accounts or () if _int_slot(getattr(a, "slot", None)) is not None}
    config = settings or {}
    max_pct = float(config.get("pinned_admission_max_pct", DEFAULT_MAX_PCT) or DEFAULT_MAX_PCT)
    min_eta = float(config.get("pinned_admission_min_eta_min", DEFAULT_MIN_ETA_MIN) or DEFAULT_MIN_ETA_MIN)
    fable_guard = bool(config.get("belkins_fable_guard", True))
    items: list[NeedItem] = []
    # Durations are told at the room's own time, as the row cells are, so a row and its item
    # never show two different waits.
    built = _finite(getattr(room, "built_at", None)) if room is not None else None
    at = float(now) if built is None else built
    read_at = float(now) if _finite(accounts_at) is None else float(accounts_at)  # type: ignore[arg-type]
    for line in lines:
        if bool(getattr(line, "helper", False)):
            continue
        pid = int(getattr(line, "pid", 0) or 0)
        row = by_key.get((pid, str(getattr(line, "session_id", "") or ""))) or by_pid.get(pid)
        state = str(getattr(line, "state", "") or "")
        place = _clean(getattr(line, "place", ""))
        # A name that is a path gives the place (SPEC-CAPACITY 19.6): it reaches the sentence,
        # the tooltip and the JSON from here.
        name = _clean(safe_name(getattr(line, "name", ""), place)) or place
        since = _finite(getattr(line, "state_since", None))
        account = str(getattr(line, "account", "") or "")
        why, until, window = "", "", ""
        since_stop = False
        if row is not None and bool(getattr(row, "awaiting_account_choice", False)):
            kind = "asking"
            since = since if state in ("waiting", "limit", "credits") else None
        elif state == "waiting":
            kind = "waiting"
        elif state == "credits":
            kind = "credits"
        elif state == "limit":
            slot = limit_slot(row) if row is not None else _int_slot(getattr(line, "slot", None))
            stop = _finite(getattr(row, "limit_since", None)) if row is not None else None
            owner_row = accts.get(slot) if slot is not None else None
            if slot is None or (accts and owner_row is None):
                # No account, or one the roster does not hold: whose it is is not known.
                owner = LimitOwner(slot=slot, why="owner_unknown", rejection="slot unavailable")
            elif owner_row is None:
                # The account is known but no usage was read at all (the CLI reads none).
                alias = account if _int_slot(getattr(line, "slot", None)) == slot else ""
                owner = LimitOwner(slot=slot, alias=alias, why="usage_unread", rejection="slot unavailable")
            else:
                owner = limit_owner(
                    owner_row,
                    slot=slot,
                    notes=notes,
                    fleet_rows=list(accts.values()),
                    fable_guard=fable_guard,
                    max_pct=max_pct,
                    min_eta_min=min_eta,
                    burn_eta_min=None if burn_eta is None else _finite(burn_eta.get(slot)),
                    ignore_scoped=bool(tuple(models or ())),
                )
                if not owner.why and read_before_stop(owner_row, stop, at=read_at):
                    # The stop is newer evidence than the figures: they cannot say it cleared.
                    owner = replace(owner, why="usage_unread")
                    since_stop = True
            account = owner.alias
            if owner.serves_now:
                kind = "open"
            else:
                kind, why = "blocked", owner.why
                if not why:
                    until, window = owner.until, owner.window
        else:
            continue
        items.append(NeedItem(
            kind=kind,
            pid=pid,
            start_us=int(getattr(line, "start_us", 0) or 0),
            name=name,
            place=place,
            account=account,
            since=since,
            until=until,
            why=why,
            words=_words(kind, since, until, at=at),
            tip=_tip(kind, name, account, why, until, window, since_stop=since_stop),
        ))
    items.sort(key=_order_key)
    ordered = tuple(items)
    count = sum(1 for item in ordered if item.kind in NOW_KINDS)
    return NeedsYou(
        built_at=float(now),
        items=ordered,
        count=count,
        blocked=len(ordered) - count,
        sentence=sentence(ordered, now=now),
    )


def display_key(needs: NeedsYou | None) -> tuple[Any, ...] | None:
    """Everything a surface draws of *needs*: the worker keeps the object it published while
    this is unchanged, and a change redraws an open panel."""
    if needs is None:
        return None
    return (
        needs.count,
        needs.blocked,
        needs.sentence,
        tuple((i.kind, i.pid, i.start_us, i.name, i.place, i.account, i.until, i.why, i.words, i.tip)
              for i in needs.items),
    )


def _json_number(value: Any) -> float | int | None:
    number = _finite(value)
    if number is None:
        return None
    return int(number) if isinstance(value, int) else round(number, 2)


def to_json(needs: NeedsYou | None) -> dict[str, Any]:
    """``bswap.needs/1``, field by field from an allow-list, never ``asdict``: no pid, no
    session id, no path."""
    if needs is None:
        needs = NeedsYou(built_at=0.0)
    return {
        "schema": NEEDS_SCHEMA,
        "count": int(needs.count),
        "blocked": int(needs.blocked),
        "sentence": str(needs.sentence),
        "items": [
            {
                "kind": str(item.kind),
                "name": safe_name(item.name, item.place),
                "place": str(item.place),
                "account": str(item.account),
                "since": _json_number(item.since),
                "until": str(item.until),
                "why": str(item.why),
            }
            for item in needs.items
        ],
    }
