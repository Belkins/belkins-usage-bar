"""The answer for agents: ``room.json``, read by ``bswap room`` and the agent gate.

``SPEC-CAPACITY.md`` section 16.1 is the contract. After every Capacity pass that built a
control room, the panel's worker writes the start-another answer to
``WIDGET_HOME/room.json`` so that something with no panel of its own (an agent, a hook, a
script) can ask "is there room on this Mac for one more" without running a Capacity pass,
which costs a process-table walk and half a second of CPU window.

What every caller may rely on:

* **Counts and words only.** The file is built field by field from an allow-list
  (:data:`FIELDS`): the verdict and its two halves, the reason codes, the machine's
  headroom, the wall share, two counts and the heavy-check queue's three counts. No session
  name, no folder, no session id, no account alias: the file sits in a folder other tools
  read, and an agent that prints it must not print a person's projects.
* **Never half-written.** It is written to a temporary file in the same folder and renamed
  over the old one (``os.replace`` is atomic on one volume), mode 0600 from its first byte.
* **Old is unknown.** :func:`read_room` returns ``None`` for a file that is missing,
  unreadable, malformed, of another schema, or older than ``max_age`` seconds: a panel
  that stopped writing (quit, hung, Capacity off) must never leave a "yes" standing.

Engine module: standard library only, importable with ``claude_swap`` and ``rumps``
masked. Nothing here reads a clock unless the caller leaves ``now`` out.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import time
from typing import Any, Mapping

from .contracts import WIDGET_HOME
from .control import REASONS, VERDICTS

ROOM_SCHEMA = "bswap.room/1"
ROOM_FILE = "room.json"
MAX_AGE_SECONDS = 60.0
"""A file older than this reads as unknown (SPEC 16.1). The panel writes every Capacity pass
(10 s by default, 300 s at most), so a quiet panel on a long interval reads unknown between
passes: an answer a minute old is not an answer about now."""
FUTURE_SLACK_SECONDS = 5.0
"""A ``written_at`` this far ahead of the reader's clock means the clock moved back: its age
is not known, so the file reads as unknown."""
READ_MAX_BYTES = 64 * 1024
"""The file is a few hundred bytes. One larger than this was not written by the panel."""

FIELDS = (
    "schema",
    "written_at",
    "read_at",
    "verdict",
    "machine",
    "quota",
    "reasons",
    "headroom",
    "wall_pct",
    "sessions",
    "helpers",
    "queue",
)
"""Every key of ``bswap.room/1``, in order. Nothing else is ever written."""

REASON_WORDS: Mapping[str, str] = {
    "memory_critical": "memory is critical",
    "swapping": "the Mac is swapping",
    "memory_wall": "compressed memory is near the limit at which macOS ends processes",
    "no_headroom": "no free memory for one more",
    "wall_near": "compressed memory is filling up",
    "pressure_warning": "memory pressure is high",
    "few_left": "few more fit",
    "heat": "the Mac is running hot",
    "cpu": "the CPU is saturated",
    "quota_full": "every account is full",
    "quota_switch": "the default login is full, another account has room",
    "quota_unknown": "accounts not read",
    "machine_unknown": "machine not read",
    "machine_stale": "machine reading is old",
    "capacity_off": "Capacity is off",
}
"""One phrase per reason code of :data:`control.REASONS`, the words ``bswap room`` prints. They
name no account: the alias the panel's own sentence uses is not in the file."""


def room_path() -> str:
    """``WIDGET_HOME/room.json``: beside the panel's other state, in the live install."""
    return os.path.join(str(WIDGET_HOME), ROOM_FILE)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _count(value: Any) -> int | None:
    """A non-negative whole number, or ``None``: an unread figure stays unknown."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _word(value: Any) -> str:
    text = str(value or "")
    return text if text in VERDICTS else "unknown"


def _wall_pct(capacity: Any) -> int | None:
    """The compressed-memory store's share as a whole percent rounded down, or ``None``."""
    machine = getattr(capacity, "machine", None)
    if machine is None:
        return None
    used = getattr(machine, "wall_used", None)
    limit = getattr(machine, "wall_limit", None)
    if _count(used) is None or _count(limit) is None or limit <= 0:
        return None
    return int(math.floor(min(1.0, used / limit) * 100))


_UNREAD_QUEUE: Mapping[str, None] = {"running": None, "waiting": None, "free": None}


def _free_slots(queue: Any) -> int | None:
    """Free slots over the queue's lanes (each lane's size less its running checks, never
    below zero), or ``None`` when any lane's size was not read: ``hq``'s folders do not say
    how many checks a lane runs at once, so today every lane's size is unknown, and a figure
    nobody read is never guessed (zero waiting is not a free lane: every slot may be held)."""
    lanes = tuple(getattr(queue, "lanes", ()) or ())
    if not lanes:
        return None
    free = 0
    for lane in lanes:
        slots, running = _count(getattr(lane, "slots", None)), _count(getattr(lane, "running", None))
        if slots is None or running is None:
            return None
        free += max(0, slots - running)
    return free


def _queue(queue: Any) -> dict[str, int | None] | None:
    """The heavy-check queue as ``{"running", "waiting", "free"}``, or ``None`` when there is no
    queue: not installed, or switched off (checks run unqueued). A queue that is installed and
    on but was not read (``None`` handed in, a lane that could not be read) is every count
    ``None``: it may be full, so ``--for heavy`` answers unknown there, never the session's
    yes (review R1)."""
    if queue is None:
        return dict(_UNREAD_QUEUE)
    if not getattr(queue, "installed", False) or getattr(queue, "off", False):
        return None
    if getattr(queue, "unavailable", ""):
        return dict(_UNREAD_QUEUE)
    running, waiting = _count(getattr(queue, "running", None)), _count(getattr(queue, "waiting", None))
    if running is None or waiting is None:
        return dict(_UNREAD_QUEUE)
    return {"running": running, "waiting": waiting, "free": _free_slots(queue)}


def _read_queue(value: Any) -> dict[str, int | None] | None:
    """The queue object as :func:`read_room` keeps it: ``None`` (no queue) for anything but an
    object; otherwise its three counts, each a whole number or ``None``. A file written before
    ``free`` existed reads ``free`` as ``None`` (lanes' size not known)."""
    if not isinstance(value, dict):
        return None
    return {key: _count(value.get(key)) for key in ("running", "waiting", "free")}


def room_doc(control_room: Any, capacity: Any, queue: Any, *, now: float) -> dict[str, Any]:
    """The ``bswap.room/1`` document, field by field from :data:`FIELDS`. Never ``asdict``:
    the room's rows hold names, folders and session ids, and none of them may reach the file."""
    start = getattr(control_room, "start", None)
    machine = _word(getattr(start, "machine", ""))
    reasons = [str(r) for r in (getattr(start, "reasons", ()) or ()) if str(r) in REASONS]
    known = machine != "unknown"
    return {
        "schema": ROOM_SCHEMA,
        "written_at": round(float(now), 3),
        "read_at": _finite(getattr(capacity, "sampled_at", None)) if capacity is not None else None,
        "verdict": _word(getattr(start, "verdict", "")),
        "machine": machine,
        "quota": _word(getattr(start, "quota", "")),
        "reasons": reasons,
        # The machine's figures only when the machine half was read: a stale reading's
        # headroom is not a figure about now.
        "headroom": _count(getattr(start, "number", None)) if known else None,
        "wall_pct": _wall_pct(capacity) if known else None,
        "sessions": len(getattr(control_room, "sessions", ()) or ()),
        "helpers": len(getattr(control_room, "helpers", ()) or ()),
        "queue": _queue(queue),
    }


def write_room(
    control_room: Any,
    capacity: Any,
    queue: Any,
    *,
    path: str | None = None,
    now: float | None = None,
) -> str:
    """Write the answer to *path* (default :func:`room_path`) and return the path.

    A temporary file in the same folder, created 0600, filled, then renamed over the old
    one, so a reader sees the old file or the new one and never a part. Raises ``OSError``
    when it cannot write; the worker logs that by type and goes on with its pass."""
    target = path or room_path()
    doc = room_doc(control_room, capacity, queue, now=time.time() if now is None else float(now))
    data = (json.dumps(doc, separators=(",", ":")) + "\n").encode("utf-8")
    folder = os.path.dirname(os.path.abspath(target))
    fd, tmp = tempfile.mkstemp(prefix="." + ROOM_FILE + ".", suffix=".tmp", dir=folder)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def read_room(
    path: str | None = None,
    *,
    max_age: float = MAX_AGE_SECONDS,
    now: float | None = None,
) -> dict[str, Any] | None:
    """The answer as a dict of :data:`FIELDS`, or ``None`` when it is unknown: the file is
    missing, unreadable, larger than :data:`READ_MAX_BYTES`, not JSON, of another schema,
    without a finite ``written_at``, older than *max_age* seconds, or written ahead of this
    clock by more than :data:`FUTURE_SLACK_SECONDS`. Unknown is never yes."""
    target = path or room_path()
    try:
        with open(target, "rb") as handle:
            raw = handle.read(READ_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > READ_MAX_BYTES:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != ROOM_SCHEMA:
        return None
    written = _finite(doc.get("written_at"))
    if written is None:
        return None
    age = (time.time() if now is None else float(now)) - written
    limit = _finite(max_age)
    if limit is None or age > limit or age < -FUTURE_SLACK_SECONDS:
        return None
    machine = doc.get("machine")
    if machine not in VERDICTS:
        return None
    reasons = doc.get("reasons")
    queue = _read_queue(doc.get("queue"))
    return {
        "schema": ROOM_SCHEMA,
        "written_at": written,
        "read_at": _finite(doc.get("read_at")),
        "verdict": _word(doc.get("verdict")),
        "machine": machine,
        "quota": _word(doc.get("quota")),
        "reasons": [r for r in reasons if isinstance(r, str) and r in REASONS] if isinstance(reasons, list) else [],
        "headroom": _count(doc.get("headroom")),
        "wall_pct": _count(doc.get("wall_pct")),
        "sessions": _count(doc.get("sessions")),
        "helpers": _count(doc.get("helpers")),
        "queue": queue,
    }


SCOPES = ("session", "heavy", "fanout")
"""What ``bswap room --for`` may ask about (SPEC 18.3): one more session, one more heavy check,
or ``fanout:N`` more agents at once."""
FANOUT_MAX = 64
"""The largest fan-out ``--for fanout:N`` takes: a swarm larger than this is not one question."""
_FANOUT_RE = re.compile(r"fanout:([1-9][0-9]?)")

SCOPE_REASON_WORDS: Mapping[str, str] = {
    "heavy_full": "a heavy check is already waiting for a lane",
    "heavy_unread": "the heavy-check queue was not read",
    "heavy_unsized": "checks are running and the heavy-check lanes' size is not known",
}
"""Words for the reason codes only a scoped answer adds. Kept apart from :data:`REASON_WORDS`,
which mirrors the panel's own codes one for one (the gate's words are checked against it)."""


def parse_scope(scope: Any) -> tuple[str, int]:
    """``(kind, n)`` for a scope string, ``n`` the fan-out (1 for the other two kinds).

    Raises ``ValueError`` for anything else, ``fanout:0``, ``fanout:65``, ``fanout:03`` and
    ``fanout:+3`` included: a scope that was not understood must never be answered as another."""
    if scope in ("session", "heavy"):
        return str(scope), 1
    match = _FANOUT_RE.fullmatch(scope) if isinstance(scope, str) else None
    if match is None or int(match.group(1)) > FANOUT_MAX:
        raise ValueError(f"scope must be session, heavy or fanout:N with N from 1 to {FANOUT_MAX}")
    return "fanout", int(match.group(1))


def _combined(*halves: str) -> str:
    """SPEC 13.4's join: ``no`` if any part says no, else ``unknown`` if any is unknown, else
    ``tight`` if any is tight, else ``yes``. The same join :func:`control.start_another` uses."""
    for word in ("no", "unknown", "tight"):
        if word in halves:
            return word
    return "yes"


def answer_for(doc: Mapping[str, Any] | None, scope: str) -> dict[str, Any]:
    """The answer of :func:`read_room` narrowed to *scope*, with one added key ``for``.

    * ``session``: the answer as it stands (one more session).
    * ``heavy`` (review R1): no queue (``null``: ``hq`` not installed or switched off) is the
      session's answer. A queue whose counts were not read is ``unknown`` (``heavy_unread``).
      ``waiting`` of at least one or ``free`` of zero is ``no`` (``heavy_full``). Running
      checks in lanes whose size was not read (``free`` null) are ``unknown``
      (``heavy_unsized``): zero waiting does not show a free lane. An idle queue (nothing
      running, nothing waiting) and free slots are the session's answer.
    * ``fanout:N``: ``yes`` when the headroom is at least N, ``tight`` when it is at least one,
      else ``no``; an unread headroom is unknown, never a guess.

    The scoped part is joined to the machine half by SPEC 13.4's rule, so a scope can only
    narrow the answer, never lift a ``no`` the machine gave; the whole answer is joined again
    with the accounts half. ``None`` (no fresh answer) stays unknown in every scope. Raises
    ``ValueError`` for a scope :func:`parse_scope` refuses."""
    kind, n = parse_scope(scope)
    canonical = f"fanout:{n}" if kind == "fanout" else kind
    if doc is None:
        return {"schema": ROOM_SCHEMA, "machine": "unknown", "verdict": "unknown", "for": canonical}
    out = dict(doc)
    machine = str(out.get("machine") or "unknown")
    if machine not in VERDICTS:
        machine = "unknown"
    reasons = [str(r) for r in out.get("reasons") or ()]
    part = "yes"
    added: str | None = None
    if kind == "heavy":
        queue = out.get("queue")
        if isinstance(queue, Mapping):
            running, waiting = _count(queue.get("running")), _count(queue.get("waiting"))
            free = _count(queue.get("free"))
            if running is None or waiting is None:
                part, added = "unknown", "heavy_unread"
            elif waiting >= 1 or free == 0:
                part, added = "no", "heavy_full"
            elif free is None and running > 0:
                part, added = "unknown", "heavy_unsized"
    elif kind == "fanout":
        headroom = _count(out.get("headroom"))
        if headroom is None:
            part = "unknown"
        elif headroom >= n:
            part = "yes"
        elif headroom >= 1:
            part, added = "tight", "few_left"
        else:
            part, added = "no", "no_headroom"
    scoped = _combined(machine, part)
    if added and scoped == part and added not in reasons:
        reasons.append(added)
    out["machine"] = scoped
    out["verdict"] = _combined(scoped, _word(out.get("quota")))
    out["reasons"] = reasons
    out["for"] = canonical
    return out


def scope_words(scope: str) -> str:
    """One line naming what was asked, for ``bswap room --for``'s text."""
    kind, n = parse_scope(scope)
    if kind == "heavy":
        return "  asked for: one more heavy check"
    if kind == "fanout":
        return f"  asked for: {n} more agent{'' if n == 1 else 's'} at once"
    return "  asked for: one more session"


def room_words(doc: Mapping[str, Any] | None, *, now: float) -> list[str]:
    """What ``bswap room`` prints: the machine's answer first (an agent acts on that half),
    then the whole answer, the counts, and how old it is. ``None`` says unknown and why."""
    if doc is None:
        return [
            "Room on this Mac: unknown",
            "No fresh answer from the usage bar: it is not running, Capacity is off, or its last "
            "answer is too old.",
        ]
    machine = str(doc.get("machine") or "unknown")
    reasons = [str(r) for r in doc.get("reasons") or ()]
    words = ", ".join(REASON_WORDS.get(r) or SCOPE_REASON_WORDS.get(r, r) for r in reasons)
    head = f"Room on this Mac: {machine}" + (f" ({words})" if words else "")
    figures = []
    headroom = doc.get("headroom")
    if headroom is not None:
        figures.append(f"room for {headroom} more by free memory")
    wall = doc.get("wall_pct")
    if wall is not None:
        figures.append(f"compressed memory at {wall}% of what macOS allows")
    lines = [head]
    if figures:
        lines.append("  " + " · ".join(figures))
    lines.append(f"  whole answer {doc.get('verdict')} · machine {machine} · accounts {doc.get('quota')}")
    sessions, helpers = doc.get("sessions"), doc.get("helpers")
    counts = []
    if sessions is not None:
        counts.append(f"{sessions} session{'' if sessions == 1 else 's'}")
    if helpers is not None:
        counts.append(f"{helpers} helper{'' if helpers == 1 else 's'}")
    queue = doc.get("queue")
    if not isinstance(queue, Mapping):
        counts.append("heavy checks not counted")
    elif queue.get("running") is None or queue.get("waiting") is None:
        counts.append("heavy checks not read")
    else:
        free = queue.get("free")
        counts.append(f"heavy checks {queue['running']} running, {queue['waiting']} waiting"
                      + ("" if free is None else f", {free} free"))
    lines.append("  " + " · ".join(counts))
    written = _finite(doc.get("written_at"))
    if written is not None:
        lines.append(f"  answered {max(0, int(now - written))} s ago")
    return lines
