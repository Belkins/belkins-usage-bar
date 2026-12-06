"""The other AI tools in the room: one line each for Codex and Antigravity (``SPEC-CAPACITY.md`` 17.2).

An engine module: standard library only, importable with ``claude_swap`` and ``rumps`` masked,
and pure. It reads only what the panel already publishes, and adds no reader of its own:

* the processes and memory of a tool's Capacity group (``capacity.tools``: ``chatgpt_codex``
  and ``antigravity``), from a reading the caller judged current, else ``None``;
* today's notional Codex spend from the cost breakdown the Cost section draws
  (``snapshot.cost.vendor_row("codex")``);
* Antigravity's own count of its running conversations (``snapshot.antigravity``), only
  when its conversation database was read (``activity.conversations_read``).

The room never claims to know these tools' sessions from a count: a count of processes is
called processes, and Antigravity's count is its own conversations. The Codex line's rows are
the sessions :mod:`cc_usage_widget.codex_sessions` proved one by one (19.4), and its tip says
how many of its processes they are. A part that was not read is a dash in the text and
``None`` in the data, never zero. A tool appears only while it is in use.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .capacity import fmt_size

VENDORS_SCHEMA = "bswap.vendors/1"
DASH = "—"

USD_NOTES = ("", "off", "indexing", "none_yet", "not_tracked")
"""Why ``usd`` is ``None``: the cost index is off, still filling, holds no Codex spend for
today, or the panel tracks no spend for this tool."""

_TOOLS = (
    # key, title, Capacity group key, noun of its count
    # The group holds the ChatGPT app as well, so the line carries the group's own title, as the
    # Memory page does: "Codex · 93 processes · 7.9 GB" would read as Codex alone.
    ("codex", "ChatGPT / Codex", "chatgpt_codex", "processes"),
    ("antigravity", "Antigravity", "antigravity", "conversations"),
)
_SPEND_STEP = 0.10


@dataclass(frozen=True)
class VendorLine:
    """One tool's line as every surface draws it."""

    key: str
    """``codex`` or ``antigravity``."""
    title: str
    count: int | None
    noun: str
    """What :attr:`count` counted: ``processes`` or ``conversations``."""
    footprint: int | None
    usd: float | None
    usd_note: str
    text: str
    """The whole line as drawn: ``ChatGPT / Codex · 4 processes · 2.3 GB · $3.10 today``."""
    tip: str
    rows: tuple[Any, ...] = ()
    """The proven Codex sessions (:class:`codex_sessions.CodexSession`), drawn as the line's
    submenu (SPEC-CAPACITY 19.4); ``()`` when there is none and on the Antigravity line."""


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def _group(capacity: Any, key: str) -> Any:
    for group in tuple(getattr(capacity, "tools", ()) or ()):
        if str(getattr(group, "key", "") or "") == key:
            return group
    return None


def _codex_spend(snapshot: Any) -> tuple[float | None, str]:
    """Today's notional Codex dollars from the Cost section's own breakdown, or why not."""
    cost = getattr(snapshot, "cost", None)
    if cost is None:
        return None, "off"
    if bool(getattr(cost, "is_partial", False)):
        return None, "indexing"
    finder = getattr(cost, "vendor_row", None)
    row = None
    if callable(finder):
        try:
            row = finder("codex")
        except Exception:
            row = None
    if row is None:
        return None, "none_yet"
    usd = _finite(getattr(row, "usd", None))
    if usd is None or usd < 0:
        return None, "none_yet"
    return usd, ""


def _usd_text(usd: float) -> str:
    return f"${usd:,.0f}" if usd >= 100 else f"${usd:.2f}"


_SINGULAR = {"processes": "process", "conversations": "conversation"}


def _plural(count: int, noun: str) -> str:
    return _SINGULAR.get(noun, noun) if count == 1 else noun


def _proven_words(rows: tuple[Any, ...]) -> str:
    """The tip's sentence on proven sessions, ``""`` when no row was given."""
    n = len(rows)
    if not n:
        return ""
    if n == 1:
        return " 1 of its processes is a proven Codex session, listed beneath it."
    return f" {n} of its processes are proven Codex sessions, listed beneath it."


def _line(key: str, title: str, noun: str, count: int | None, footprint: int | None,
          usd: float | None, usd_note: str, *, absent: bool = False,
          rows: tuple[Any, ...] = ()) -> VendorLine:
    """One line. *absent*: a current Capacity reading holds no group for the tool, which is not
    a zero (Capacity leaves out a process whose memory it could not read, and records no count
    of them), so the count and the memory are dashes and the tip says why."""
    parts = [title, f"{DASH} {noun}" if count is None else f"{count} {_plural(count, noun)}",
             DASH if footprint is None else fmt_size(footprint)]
    if usd_note != "not_tracked":
        parts.append(f"{DASH} today" if usd is None else f"{_usd_text(usd)} today")
    if key == "codex":
        what = ("the processes of its ChatGPT and Codex apps and CLI on this Mac" if count is not None
                else "its processes, which were not found among those read" if absent
                else "its processes, which were not read")
        spend = {
            "": "today's spend is notional, from its transcripts",
            "off": "today's spend was not read",
            "indexing": "today's spend is still being indexed",
            "none_yet": "no spend is recorded for it today",
        }.get(usd_note, "today's spend was not read")
        tip = f"{title}: the count is {what}, not its sessions, and {spend}."
    else:
        what = ("its own count of conversations running now" if count is not None
                else "its own count of conversations, which was not read")
        tip = (f"Antigravity: the count is {what}, the memory is its processes', "
               "and its spend is not tracked here.")
    if footprint is None:
        tip = tip[:-1] + "; its memory was not read."
    tip += _proven_words(rows)
    return VendorLine(key=key, title=title, count=count, noun=noun, footprint=footprint, usd=usd,
                      usd_note=usd_note, text=" · ".join(parts), tip=tip, rows=rows)


def build(capacity: Any, snapshot: Any, *, now: float, codex_rows: Any = ()) -> tuple[VendorLine, ...]:
    """The tools in use, in a fixed order (Codex, then Antigravity).

    *codex_rows* are the proven Codex sessions (:func:`codex_sessions.read`): they become the
    Codex line's :attr:`VendorLine.rows`, keep it in use, and its tip says how many of its
    processes they are; with none the tip says nothing of sessions, since ``()`` cannot tell
    "none proven" from "not read".

    *capacity* is a Capacity reading the caller judged current, else ``None``: then no count
    of processes and no memory is drawn. A tool is in use while its group has a process now,
    or it has a figure for today (Codex: a spend row today; Antigravity: a running
    conversation). *now* is accepted for symmetry with the other builders; nothing here ages."""
    del now
    out: list[VendorLine] = []
    agy = getattr(snapshot, "antigravity", None)
    proven = tuple(codex_rows or ())
    for key, title, group_key, noun in _TOOLS:
        group = _group(capacity, group_key) if capacity is not None else None
        procs = _count(getattr(group, "procs", None)) if group is not None else None
        footprint = _count(getattr(group, "footprint", None)) if group is not None else None
        running_now = bool(procs)
        # A current reading with no group is not a zero: Capacity skips a process whose memory
        # it could not read and records no count of them, so "none found" is all it says.
        absent = capacity is not None and group is None
        if key == "codex":
            usd, note = _codex_spend(snapshot)
            count = procs
            in_use = running_now or usd is not None or bool(proven)
        else:
            usd, note = None, "not_tracked"
            activity = getattr(agy, "activity", None) if agy is not None else None
            # A missing or unreadable conversation database gives zeros that were not read.
            read = activity is not None and getattr(activity, "conversations_read", False) is True
            count = _count(getattr(activity, "running_conversations", None)) if read else None
            in_use = running_now or bool(count)
        if not in_use:
            continue
        out.append(_line(key, title, noun, count, footprint, usd, note, absent=absent and key == "codex",
                         rows=proven if key == "codex" else ()))
    return tuple(out)


def _step(value: Any, step: float) -> int | None:
    number = _finite(value)
    return None if number is None else int(round(number / step))


def display_key(lines: Any) -> tuple[Any, ...]:
    """What makes the worker publish for the vendor lines alone: which tools are in use, their
    counts, spend to $0.10, and whether memory was read. A memory figure moves a few MB on
    most passes and rides with the next publish, as Capacity's own figures do, so jitter
    never costs a menu rebuild."""
    return tuple(
        (line.key, line.count, line.noun, line.footprint is None, _step(line.usd, _SPEND_STEP), line.usd_note,
         tuple(_row_key(row) for row in tuple(getattr(line, "rows", ()) or ())))
        for line in tuple(lines or ())
    )


def _row_key(row: Any) -> tuple[Any, ...]:
    """A proven session's identity and words, without its memory or its age: a row coming,
    going, or moving to another thread or account publishes; its memory and its minutes ride
    with the next publish."""
    return (getattr(row, "pid", None), getattr(row, "start_us", None), getattr(row, "thread", None),
            getattr(row, "account", None), getattr(row, "place", None), getattr(row, "footprint", None) is None)


def _row_json(row: Any) -> dict[str, Any]:
    """One proven session, field by field from an allow-list: no pid, no path, no full id."""
    footprint = _count(getattr(row, "footprint", None))
    running_for = _finite(getattr(row, "running_for", None))
    return {
        "place": str(getattr(row, "place", "") or ""),
        "account": str(getattr(row, "account", "") or ""),
        "thread": str(getattr(row, "thread", "") or ""),
        "footprint": footprint,
        "running_for": None if running_for is None else int(running_for),
    }


def to_json(lines: Any) -> dict[str, Any]:
    """``bswap.vendors/1``: the lines field by field from an allow-list, never ``asdict``."""
    return {"schema": VENDORS_SCHEMA, "lines": [
        {
            "key": str(line.key),
            "title": str(line.title),
            "count": None if line.count is None else int(line.count),
            "noun": str(line.noun),
            "footprint": None if line.footprint is None else int(line.footprint),
            "usd": None if line.usd is None else round(float(line.usd), 2),
            "usd_note": str(line.usd_note),
            "text": str(line.text),
            "rows": [_row_json(row) for row in tuple(getattr(line, "rows", ()) or ())],
        }
        for line in tuple(lines or ())
    ]}
