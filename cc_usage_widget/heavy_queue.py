"""A read-only look at the heavy-check queue (``hq``) another tool keeps on this Mac.

``hq`` runs heavy checks (test suites, builds) a few at a time, in two lanes: ``mem`` for checks
that need memory and ``cpu`` for checks that need the processor. Its state is a folder of small
files, and its own locking lives in that folder. The contract, as that tool's session wrote it:

* installed means ``~/.local/bin/hq`` exists; until then the panel says ``not installed``;
* the lanes live in ``/private/tmp/heavy-queue/mem/`` and ``/private/tmp/heavy-queue/cpu/``;
* ``slot-<i>`` files hold one JSON record each (keys ``slot``, ``pid``, ``hq_pid``, ``label``,
  ``since``, ``cwd``, ``cmd``, ``session``, ``alive``); slot ``over-0`` is a run that gave up
  waiting after 45 minutes and runs over the limit;
* ``wait-<pid>-<token>`` files are the queue;
* the off switch is the file ``~/.claude/state/heavy-queue/OFF``;
* the record of finished runs is ``~/.claude/state/heavy-queue/runs.jsonl`` (mode 0600, one JSON
  line per run, moved to ``runs.jsonl.1`` at 5 MB). Keys as measured on 5 December 2026: ``ts``
  (the end, UTC ISO), ``lane``, ``label``, ``how`` (``slot``, ``lent``, ``overflow``, ``busy``),
  ``slot``, ``waited_s``, ``ran_s``, ``exit``, ``cwd``, ``session``, ``argv0``, ``pid`` and on
  some ``cores``. :func:`read_runs` reads ``ts``, ``how``, ``waited_s`` and ``ran_s`` and nothing
  else.

Why this module only reads: a reader that creates, touches, renames or deletes anything under
the queue's folder can break the tool's lock, and two checks would then run where one was
allowed. So :func:`read_queue` lists the two folders, opens each slot file for reading, takes
the session id out of it and counts the wait files. It never runs ``hq``, never follows a link,
and never writes. Every path is a parameter so a test can point it at a folder of its own.

What reaches :class:`QueueState`: counts, the lane's name, and Claude Code session ids (a
UUID, checked by shape). A record's ``cwd``, ``cmd`` and ``label`` are never read into a field:
they name a person's folders and commands (the privacy rule of SPEC-CAPACITY 2.9).

Standard library only: the CLI imports it on a bare interpreter.
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
import stat
import time
from dataclasses import dataclass
from typing import Any, Callable

QUEUE_ROOT = "/private/tmp/heavy-queue"
"""Where ``hq`` keeps its lanes. Never written by this module."""

HQ_PATH = os.path.expanduser("~/.local/bin/hq")
"""The tool itself: its presence is what "installed" means."""

OFF_PATH = os.path.expanduser("~/.claude/state/heavy-queue/OFF")
"""The off switch: while this file exists ``hq`` runs every check at once, unqueued."""

LANES = ("mem", "cpu")
"""The two lanes, in the order a surface lists them."""

SLOT_PREFIX = "slot-"
WAIT_PREFIX = "wait-"

RECORD_MAX_BYTES = 16 * 1024
"""A slot record is a line of JSON. One larger than this is not a record ``hq`` wrote: it is
not parsed (its slot still counts as held, with no session)."""

ENTRIES_MAX = 4096
"""At most this many names are looked at in one lane. The folder sits in ``/private/tmp``,
where anyone can drop files; a flood there must not stall the worker's pass. The folder is
walked one entry at a time and the walk stops here, so neither the listing nor any sort grows
with a flood; a lane that holds more is ``unavailable`` (drawn "not read"), never counted from
the part that was looked at, which could leave its real slots out and say zero."""

_SESSION_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
"""A Claude Code session id. Anything else in the ``session`` key (a path, a label, a
command) is dropped, so no folder or command can reach a surface through that key."""

_WAIT_RE = re.compile(r"wait-\d+-[A-Za-z0-9._-]+")
"""``wait-<pid>-<token>``: one waiting run."""

_SLOT_RE = re.compile(r"slot-(?:\d+|over-\d+)")
"""``slot-<i>`` held within the limit, or ``slot-over-<i>`` for a run that stopped waiting."""


@dataclass(frozen=True)
class QueueLane:
    """One lane as every surface draws it. No path, no command, no label."""

    name: str
    """``mem`` or ``cpu``."""
    slots: int | None
    """How many checks the lane runs at once, or ``None``: the folder does not say, and a
    number that was not read is never guessed."""
    running: int
    """Held slots whose record does not say the run has ended (``alive`` false)."""
    waiting: int
    """``wait-*`` files: runs waiting for a slot."""
    sessions: tuple[str, ...] = ()
    """Claude Code session ids of the running checks' holders, each once, in slot order.
    Only ids that have the shape of one: never a folder, a command or a label."""


@dataclass(frozen=True)
class QueueState:
    """What the worker publishes as ``UiSnapshot.queue`` (SPEC-CAPACITY 15.7's heavy checks)."""

    installed: bool
    """``hq`` exists. While it does not, nothing else is read and ``lanes`` is empty."""
    off: bool
    """The off switch is there: checks run unqueued."""
    unavailable: str = ""
    """Why the lanes could not be read, in plain words; ``""`` when they were (or when the tool
    is not installed, which says so on its own). While it is set ``lanes`` is empty: a figure
    that could not be read is unknown, never zero."""
    lanes: tuple[QueueLane, ...] = ()
    read_at: float = 0.0
    """When it was read (``time.time()``)."""

    @property
    def running(self) -> int:
        return sum(lane.running for lane in self.lanes)

    @property
    def waiting(self) -> int:
        return sum(lane.waiting for lane in self.lanes)


def queue_words(state: QueueState | None) -> str:
    """``not installed``, ``off``, ``not read`` or ``1 running, 2 waiting``: the one line the
    Memory page and the native menus print (widget-design-decision, Memory page)."""
    if state is None:
        return "not read"
    if not state.installed:
        return "not installed"
    if state.off:
        return "off"
    if state.unavailable:
        return "not read"
    return f"{state.running} running, {state.waiting} waiting"


def _exists(path: str) -> bool:
    """Something at *path*, a link counted as there (lstat): the off switch is a marker file."""
    try:
        os.lstat(path)
    except OSError:
        return False
    return True


def _session_of(path: str) -> tuple[bool, str]:
    """``(alive, session id)`` of one slot record. A record that cannot be read or parsed is
    a held slot with no session: the slot file exists, so a run holds it. Opened read-only
    with ``O_NOFOLLOW`` (a link planted in ``/private/tmp`` is not followed) and read at most
    :data:`RECORD_MAX_BYTES`; only ``alive`` and ``session`` are looked at."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return True, ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return True, ""
        raw = os.read(fd, RECORD_MAX_BYTES + 1)
    except OSError:
        return True, ""
    finally:
        os.close(fd)
    if len(raw) > RECORD_MAX_BYTES:
        return True, ""
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return True, ""
    if not isinstance(record, dict):
        return True, ""
    alive = record.get("alive", True) is not False
    session = record.get("session")
    sid = session if isinstance(session, str) and _SESSION_RE.fullmatch(session) else ""
    return alive, sid.lower()


class LaneFlooded(OSError):
    """A lane holds more than :data:`ENTRIES_MAX` names: it is not counted (see there)."""


def _read_lane(root: str, name: str) -> QueueLane:
    """One lane. A folder that does not exist holds no run: ``hq`` makes it at its first run,
    and ``/private/tmp`` is emptied at every restart. Any other failure to list it raises
    ``OSError`` for :func:`read_queue` to turn into ``unavailable``, and so does a lane with
    more than :data:`ENTRIES_MAX` names (:class:`LaneFlooded`).

    The walk keeps only the names a slot or wait file has, and each must be a regular file
    by ``DirEntry.is_file(follow_symlinks=False)`` (a link planted among them is not counted;
    by Python's documentation the type usually comes with the listing, with no call of its
    own; a stray name is dropped by its shape first in any case). Slots are
    read in name order once the walk is done, so the sessions keep slot order."""
    folder = os.path.join(root, name)
    waiting = 0
    slots: list[str] = []
    looked = 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                looked += 1
                if looked > ENTRIES_MAX:
                    raise LaneFlooded(f"more than {ENTRIES_MAX} names")
                is_wait = bool(_WAIT_RE.fullmatch(entry.name))
                if not is_wait and not _SLOT_RE.fullmatch(entry.name):
                    continue
                try:
                    regular = entry.is_file(follow_symlinks=False)
                except OSError:
                    regular = False
                if not regular:
                    continue
                if is_wait:
                    waiting += 1
                else:
                    slots.append(entry.name)
    except FileNotFoundError:
        return QueueLane(name, None, 0, 0, ())
    running = 0
    sessions: list[str] = []
    for slot in sorted(slots):
        alive, sid = _session_of(os.path.join(folder, slot))
        if not alive:
            continue
        running += 1
        if sid and sid not in sessions:
            sessions.append(sid)
    return QueueLane(name, None, running, waiting, tuple(sessions))


def read_queue(
    root: str = QUEUE_ROOT,
    hq_path: str = HQ_PATH,
    off_path: str = OFF_PATH,
    *,
    clock: Callable[[], float] = time.time,
) -> QueueState:
    """The queue as it is now. Never raises, never writes, never runs ``hq``.

    Not installed: nothing under *root* is read. A lane that cannot be listed (a permission,
    a file where the folder should be) makes the whole reading ``unavailable`` with the reason
    in words and no lane, so a surface says "not read" rather than "0 running"."""
    at = float(clock())
    # "Exists", as the tool's contract says: an installer may leave a link there.
    if not _exists(hq_path):
        return QueueState(installed=False, off=_exists(off_path), read_at=at)
    off = _exists(off_path)
    lanes: list[QueueLane] = []
    for name in LANES:
        try:
            lanes.append(_read_lane(root, name))
        except LaneFlooded:
            return QueueState(True, off, f"the {name} lane holds too many files to read", (), at)
        except NotADirectoryError:
            return QueueState(True, off, f"the {name} lane is not a folder", (), at)
        except PermissionError:
            return QueueState(True, off, f"the {name} lane could not be opened", (), at)
        except OSError as exc:
            return QueueState(True, off, f"the {name} lane could not be read ({type(exc).__name__})", (), at)
    return QueueState(True, off, "", tuple(lanes), at)


RUNS_PATH = os.path.expanduser("~/.claude/state/heavy-queue/runs.jsonl")
"""The tool's record of finished runs. Never written by this module; ``hq`` moves it to
``runs.jsonl.1`` at 5 MB, so :func:`read_runs` reads that one too."""

RUNS_MAX_BYTES = 6 * 1024 * 1024
"""At most this much of each record file is read, from its end: ``hq`` moves the file aside at
5 MB, so a larger one was not left by it, and a pass must not parse a flood."""

WAIT_FLOOR_SECONDS = 1.0
"""A run that waited this long or longer counts as a wait. Measured on 5 December 2026: of 365
runs that took a slot, 190 waited under one second (the slot was free and the record keeps the
time of taking it), 171 waited between 1 s and 26 min."""

_QUEUED_HOW = frozenset({"slot", "overflow"})
"""Runs that took a slot of their own. ``lent`` runs ride inside another run's slot and never
queue; ``busy`` runs were refused and never ran."""


@dataclass(frozen=True)
class QueueRuns:
    """The queue's own totals over a span of time: counts and seconds, no label, no folder."""

    runs: int
    """Runs that took a slot of their own and ended in the span."""
    waits: int
    """Of those, how many waited :data:`WAIT_FLOOR_SECONDS` or longer for it."""
    longest_wait: float
    """The longest of those waits, in seconds; ``0.0`` when no run waited."""


_READ_CHUNK = 256 * 1024
"""The record is read in pieces of this size, so a read never holds a whole file (X20)."""

_TS_LEADS = (b'{"ts": "', b'{"ts":"')
"""How a record line begins when ``ts`` is its first key, as ``hq`` writes it (measured on
5 December 2026: 902 of 902 lines began ``{"ts": "``). The ten bytes after it are the day."""


def _window_days(start: float, end: float) -> frozenset[bytes] | None:
    """The UTC days (``b"2026-12-05"``) a run that ended in ``[start, end)`` can carry in its
    ``ts``, with one day more on each side for a time written with an offset; ``None`` when the
    window is not a span of finite times this side of a year, and every line is then parsed."""
    if not (math.isfinite(start) and math.isfinite(end)) or end - start > 366 * 86400.0:
        return None
    try:
        first = _dt.datetime.fromtimestamp(start, _dt.timezone.utc).date() - _dt.timedelta(days=1)
        last = _dt.datetime.fromtimestamp(max(start, end), _dt.timezone.utc).date() + _dt.timedelta(days=1)
    except (OverflowError, OSError, ValueError):
        return None
    days = set()
    while first <= last:
        days.add(first.isoformat().encode("ascii"))
        first += _dt.timedelta(days=1)
    return frozenset(days)


def _maybe_in_window(line: bytes, days: frozenset[bytes] | None) -> bool:
    """Whether *line* can hold a run of the window, told without parsing it: the day after a
    leading ``ts``, or, when ``ts`` is not the first key, a window day's text anywhere in it."""
    if days is None:
        return True
    for lead in _TS_LEADS:
        if line.startswith(lead):
            return line[len(lead) : len(lead) + 10] in days
    return any(day in line for day in days)


def _number(value: Any) -> float | None:
    """A count of seconds the record holds, or ``None`` when it holds none (absent, text, a
    bool, not finite, negative)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _tally_record(path: str, start: float, end: float, days: frozenset[bytes] | None, acc: list[float]) -> bool:
    """Add the runs of *path* that ended in ``[start, end)`` to *acc* (``[runs, waits,
    longest]``), reading the last :data:`RUNS_MAX_BYTES` of it in :data:`_READ_CHUNK` pieces.
    ``True`` when the file was read or is not there, ``False`` when one is there and cannot be
    read as a regular file (a link is not followed)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return False
        offset = max(0, info.st_size - RUNS_MAX_BYTES)
        os.lseek(fd, offset, os.SEEK_SET)
        skip_first = offset > 0  # the read began inside a line
        left = RUNS_MAX_BYTES
        carry = b""
        while left > 0:
            chunk = os.read(fd, min(left, _READ_CHUNK))
            if not chunk:
                break
            left -= len(chunk)
            lines = (carry + chunk).split(b"\n")
            carry = lines.pop()
            for line in lines:
                if skip_first:
                    skip_first = False
                    continue
                _tally_line(line, start, end, days, acc)
        if carry and not skip_first:
            _tally_line(carry, start, end, days, acc)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def _tally_line(line: bytes, start: float, end: float, days: frozenset[bytes] | None, acc: list[float]) -> None:
    if not _maybe_in_window(line, days):
        return
    try:
        record = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return
    if not isinstance(record, dict) or record.get("how") not in _QUEUED_HOW:
        return
    ended = _end_of(record.get("ts"))
    if ended is None or not start <= ended < end:
        return
    waited, ran = _number(record.get("waited_s")), _number(record.get("ran_s"))
    if waited is None or ran is None:
        return  # not a run this reader can count, never one that waited zero (X13)
    acc[0] += 1
    if waited >= WAIT_FLOOR_SECONDS:
        acc[1] += 1
        acc[2] = max(acc[2], waited)


def _end_of(stamp: Any) -> float | None:
    """``2026-12-05T21:44:05.685Z`` as seconds since the epoch, or ``None``."""
    if not isinstance(stamp, str) or len(stamp) > 40:
        return None
    text = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
    try:
        moment = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.timestamp()


def read_runs(start: float, end: float, path: str = RUNS_PATH) -> QueueRuns | None:
    """The queue's totals for runs that ended in ``[start, end)``, from its record of runs.

    Read-only, as the rest of this module: both files are opened with ``O_NOFOLLOW`` and only
    ``ts``, ``how``, ``waited_s`` and ``ran_s`` of a line are looked at. No file yet means no run
    has ended: zero. A file that is there and cannot be read makes the totals unknown
    (``None``), never zero. A line that is not a record is skipped: ``hq`` appends lines without
    a lock; so is a record without a numeric ``waited_s`` and ``ran_s`` (X13 of the wave 7 fix
    round).

    What a call costs (X20): the moved-aside file is not opened when it last changed before
    *start* (it holds no run that ended later); a line is parsed only when its leading bytes
    say its day can be in the window; and each file is read in pieces, so a call never holds a
    whole file. Measured on 5 December 2026 for a synthetic 5 MB live file of earlier days plus
    today's runs, beside a 5 MB moved-aside file of three days before: 356 ms and a 15.8 MB
    peak before, 21 ms and 1.1 MB after. This Mac's own record (289 KB, nearly all of it today,
    no moved-aside file) went from a 1.3 MB to a 0.8 MB peak at about 7 ms either way."""
    acc: list[float] = [0, 0, 0.0]
    days = _window_days(start, end)
    rotated = path + ".1"
    try:
        info = os.lstat(rotated)
    except FileNotFoundError:
        info = None
    except OSError:
        return None
    if info is not None and not (stat.S_ISREG(info.st_mode) and info.st_mtime < start):
        if not _tally_record(rotated, start, end, days, acc):
            return None
    if not _tally_record(path, start, end, days, acc):
        return None
    return QueueRuns(int(acc[0]), int(acc[1]), float(acc[2]))


def queue_key(state: QueueState | None) -> tuple[object, ...] | None:
    """Everything a surface draws from *state*, without the time it was read: two readings
    with the same key draw the same, so the worker need not rebuild a menu for the second."""
    if state is None:
        return None
    return (state.installed, state.off, state.unavailable, state.lanes)
