"""Which tuning would help this Mac: three habits, measured read-only (SPEC-CAPACITY 19.2).

The CTO's write-up names three habits that fill a Mac: test runners that fork a worker per core,
whole-repository typechecks run again and again, and heavy runs that go around the Mac-wide
queue. This module counts what the panel can see of each, one Capacity pass at a time, keeps
the counters per local day in ``tuning.json`` and says what they show once there are enough.

What is measured, and what is not (probed on this Mac on 5 December 2026):

* **Test workers** are counted by label from ``CapacitySnapshot.dev_counts``: only processes
  whose label names a test worker (:data:`TEST_WORKER_LABELS`: jest's ``processChild.js`` and
  vitest's worker). vitest (2.1, 3.2 and 4.0 are installed here) titles its runner
  ``node (vitest)`` and every forked worker ``node (vitest N)``; ``capacity.label_for`` reads
  those titles as ``node vitest`` and ``node vitest worker``. The count is never guessed from
  the number of ``node`` processes.
* **Typecheck runs** are the processes labelled as a typechecker (:data:`TYPECHECK_LABELS`).
  A run is counted as started when a pass sees more of them than the pass before, and as
  overlapping when two or more run after it starts. A pass comes every 10 s by default, so a
  run shorter than that can be missed: the figures are lower bounds and the words say "seen".
  The TypeScript 7 compiler (``tsgo``) is a developer tool by ``capacity.is_dev_tool``, so its
  native runs reach ``dev_counts`` and are counted.
* **Going around the queue** is counted only where it is certain: a pass where the queue is
  installed, switched on, read, holds no run in either lane, and a test or typecheck process
  runs. Such a process cannot be under the queue. A pass where the queue holds a run says
  nothing either way (``dev_counts`` carries no parent chain), so it is not counted as either.
* **The queue's own totals** (runs that took a slot, how many waited a second or more, the
  longest wait) come from its record of runs through :func:`heavy_queue.read_runs`.

What is kept: counts and sums per day, nothing else. No label, no name, no folder, no path, no
command line reaches the file or a finding: labels are compared with fixed sets and dropped.
A finding is made only from counters of at least :data:`MIN_DAYS` days and says its numbers.
Nothing here changes a repository or a setting; the words name what was measured.

Standard library only: the CLI imports it on a bare interpreter.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import math
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from . import heavy_queue
from .capacity import fmt_size
from .contracts import WIDGET_HOME

TUNING_SCHEMA = "bswap.tuning/1"
TUNING_FILE = "tuning.json"

KEEP_DAYS = 35
"""Days kept in the file: five weeks, enough to read a change as before and after."""

MIN_DAYS = 3
"""A finding, or a span called better, needs counters of at least this many days: one or two
days are one bad afternoon, not a habit."""

WORKERS_FLOOR = 4
"""Test workers at once from which the habit is named: a runner that forks one per core starts
far more on this Mac's cores, a runner held to two or three is already tuned."""

TYPECHECK_OVERLAP_FLOOR = 3
"""Typecheck starts that overlapped another, over the span, from which the habit is named."""

QUEUE_FRESH_SECONDS = 30.0
"""A queue reading this far from the Capacity pass is not about the same moment: such a pass
is not counted for the queue."""

RUNS_EVERY_SECONDS = 60.0
"""The queue's record of runs is read at most once a minute (a parse of up to 5 MB)."""

READ_MAX_BYTES = 256 * 1024
"""``tuning.json`` holds 35 short records: one larger than this was not written here."""

TEST_WORKER_LABELS = frozenset({"node processChild.js", "node vitest worker"})
"""Labels (``capacity.label_for``) that are a test runner's forked worker by their own name:
jest-worker's child, and vitest's worker, which titles itself ``node (vitest N)``."""

TYPECHECK_LABELS = frozenset({"tsc", "node tsc", "node vue-tsc", "tsgo", "node tsgo"})
"""Labels of a typecheck run. A launcher (``pnpm typecheck``) is left out: its child is the
run, and counting both would make one run look like two that overlap."""

TEST_RUNNER_LABELS = frozenset(
    {"node vitest", "node vitest.mjs", "vitest", "node jest", "jest", "python3 -m pytest", "python -m pytest", "pytest"}
)
"""Labels of a test runner's own process, while it still carries its name."""

HEAVY_LABELS = TEST_WORKER_LABELS | TYPECHECK_LABELS | TEST_RUNNER_LABELS | frozenset({"node tsgolint", "tsgolint"})
"""The heavy checks the queue is for: tests, typechecks and type-aware lint."""

FINDING_KEYS = ("forked_workers", "repeated_typechecks", "queue_bypass")

_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

_COUNT_FIELDS = (
    "passes",
    "workers_most",
    "workers_bytes",
    "typecheck_runs",
    "typecheck_overlaps",
    "queue_passes",
    "bypass_passes",
    "bypass_most",
)
_QUEUE_FIELDS = ("queue_runs", "queue_waits")


@dataclass(frozen=True)
class TuningDay:
    """One local day's counters. Counts and sums only: ``day`` is a date, nothing names a thing."""

    day: str
    """``YYYY-MM-DD``, the Mac's local day."""
    passes: int = 0
    """Capacity passes that carried a developer-tool count."""
    workers_most: int = 0
    """The most test workers seen at once (:data:`TEST_WORKER_LABELS`)."""
    workers_bytes: int = 0
    """The most memory those workers held at once, in bytes."""
    typecheck_runs: int = 0
    """Typecheck runs seen starting."""
    typecheck_overlaps: int = 0
    """Of those, how many started while another typecheck ran."""
    queue_passes: int = 0
    """Passes where the queue was installed, on and read at the same moment."""
    bypass_passes: int = 0
    """Of those, passes where a heavy check ran while the queue held no run."""
    bypass_most: int = 0
    """The most heavy-check processes seen at once in such a pass."""
    queue_runs: int | None = None
    """Runs that took a queue slot and ended this day; ``None`` until the record was read."""
    queue_waits: int | None = None
    """Of those, runs that waited a second or more; ``None`` until read."""
    queue_wait_longest: float | None = None
    """The longest wait in seconds; ``None`` until read."""


class TuningUnread(OSError):
    """:func:`save` was asked to write the panel's file while that file is there and unread."""


Finding = tuple[str, str, str]
"""``(key, text, tip)``: ``key`` one of :data:`FINDING_KEYS`."""


@dataclass(frozen=True)
class TuningReport:
    days: tuple[TuningDay, ...]
    findings: tuple[Finding, ...]
    schema: str = TUNING_SCHEMA


@dataclass(frozen=True)
class TuningSpan:
    """The counters of several days taken together, for :func:`compare`."""

    days: int
    """Days with at least one measured pass."""
    workers_most: int
    workers_bytes: int
    typecheck_runs: int
    typecheck_overlaps: int
    queue_days: int
    """Days with at least one pass where the queue was on."""
    bypass_passes: int
    bypass_most: int
    queue_runs: int | None
    queue_waits: int | None
    queue_wait_longest: float | None


@dataclass(frozen=True)
class TuningCompare:
    """Two spans side by side. ``verdicts`` holds ``(key, word)`` for each finding key, the word
    one of ``better``, ``worse``, ``no change``, ``too few days`` (the later span has fewer than
    :data:`MIN_DAYS` days, or the earlier one has none)."""

    before: TuningSpan
    after: TuningSpan
    verdicts: tuple[tuple[str, str], ...]
    schema: str = TUNING_SCHEMA


# ---------------------------------------------------------------------------
# Days
# ---------------------------------------------------------------------------


def _day_of(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


def _day_bounds(day: str) -> tuple[float, float]:
    """The local day's start and the next day's start, as epoch seconds (a DST day is 23 or 25 h)."""
    date = _dt.date.fromisoformat(day)
    following = date + _dt.timedelta(days=1)
    start = time.mktime((date.year, date.month, date.day, 0, 0, 0, 0, 0, -1))
    end = time.mktime((following.year, following.month, following.day, 0, 0, 0, 0, 0, -1))
    return start, end


def _kept(days: Iterable[TuningDay], newest: str) -> list[TuningDay]:
    """*days* within :data:`KEEP_DAYS` of *newest* (that day counted), oldest first, one per day."""
    try:
        floor = _dt.date.fromisoformat(newest) - _dt.timedelta(days=KEEP_DAYS - 1)
    except ValueError:
        return []
    by_day: dict[str, TuningDay] = {}
    for item in days:
        try:
            date = _dt.date.fromisoformat(item.day)
        except ValueError:
            continue
        if date >= floor and item.day <= newest:
            by_day[item.day] = item
    return [by_day[key] for key in sorted(by_day)][-KEEP_DAYS:]


def _one_per_day(days: Iterable[TuningDay]) -> list[TuningDay]:
    """*days* with each date once, oldest first; of several records of one date the last
    stands. What :func:`report`, :func:`span` and :func:`compare` count, whatever they are
    handed: a date given three times is one day of evidence, not three."""
    by_day: dict[str, TuningDay] = {}
    for item in days:
        by_day[item.day] = item
    return [by_day[key] for key in sorted(by_day)]


def _added(theirs: TuningDay, ours: TuningDay) -> TuningDay:
    """One date's counters from the file and from this session, which saw other passes."""
    return dataclasses.replace(
        theirs,
        passes=theirs.passes + ours.passes,
        workers_most=max(theirs.workers_most, ours.workers_most),
        workers_bytes=max(theirs.workers_bytes, ours.workers_bytes),
        typecheck_runs=theirs.typecheck_runs + ours.typecheck_runs,
        typecheck_overlaps=theirs.typecheck_overlaps + ours.typecheck_overlaps,
        queue_passes=theirs.queue_passes + ours.queue_passes,
        bypass_passes=theirs.bypass_passes + ours.bypass_passes,
        bypass_most=max(theirs.bypass_most, ours.bypass_most),
        queue_runs=theirs.queue_runs if ours.queue_runs is None else ours.queue_runs,
        queue_waits=theirs.queue_waits if ours.queue_runs is None else ours.queue_waits,
        queue_wait_longest=theirs.queue_wait_longest if ours.queue_runs is None else ours.queue_wait_longest,
    )


# ---------------------------------------------------------------------------
# One pass
# ---------------------------------------------------------------------------


def _tally(counts: Any) -> tuple[int, int, int, int] | None:
    """``(workers, worker bytes, typechecks, heavy)`` from ``dev_counts``, or ``None`` when it is
    not a tuple of ``(label, count, footprint)``. Labels are compared and dropped here."""
    if not isinstance(counts, (tuple, list)):
        return None
    workers = worker_bytes = typechecks = heavy = 0
    for item in counts:
        if not isinstance(item, (tuple, list)) or len(item) != 3:
            return None
        label, count, footprint = item
        if not isinstance(label, str) or isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return None
        size = footprint if isinstance(footprint, int) and not isinstance(footprint, bool) and footprint > 0 else 0
        if label in TEST_WORKER_LABELS:
            workers += count
            worker_bytes += size
        if label in TYPECHECK_LABELS:
            typechecks += count
        if label in HEAVY_LABELS:
            heavy += count
    return workers, worker_bytes, typechecks, heavy


def _queue_on(queue: Any, at: float) -> bool:
    """The queue was installed, switched on and read, at about the moment of the pass."""
    if queue is None or not getattr(queue, "installed", False) or getattr(queue, "off", True):
        return False
    if getattr(queue, "unavailable", "x") or not getattr(queue, "lanes", ()):
        return False
    read_at = getattr(queue, "read_at", None)
    if not isinstance(read_at, (int, float)) or not math.isfinite(read_at):
        return False
    return abs(float(read_at) - at) <= QUEUE_FRESH_SECONDS


class Tuner:
    """The days kept in memory and what one pass needs of the pass before it."""

    def __init__(
        self,
        days: Iterable[TuningDay] = (),
        *,
        runs_reader: Callable[[float, float], heavy_queue.QueueRuns | None] | None = None,
        loaded: bool = True,
    ) -> None:
        self.days: list[TuningDay] = list(days)
        self.loaded = loaded
        """Whether :attr:`days` hold what the file holds (or there is no file). ``False`` while
        tuning.json is there and could not be read: the days are this session's only, and
        :func:`save` does not write them over the file (X13 of the wave 7 fix round)."""
        self._typechecks: int | None = None
        self._runs_at: float | None = None
        self._runs_day = ""
        self._runs_reader = runs_reader or heavy_queue.read_runs
        self._lock = threading.Lock()

    def observe(self, snapshot: Any, queue: Any, now: float) -> tuple[TuningDay, ...]:
        with self._lock:
            self._observe(snapshot, queue, float(now))
            return tuple(self.days)

    def adopt(self, days: Iterable[TuningDay]) -> None:
        """Take in the days of a file that could now be read, this session's counts added to
        them: passes, starts and overlaps are summed, the most at once is the larger, and the
        queue's totals are this session's when it read them (each read covers the whole day).
        From here on the days may be saved over the file."""
        with self._lock:
            mine = {item.day: item for item in self.days}
            merged: list[TuningDay] = []
            for theirs in _one_per_day(days):
                ours = mine.pop(theirs.day, None)
                merged.append(theirs if ours is None else _added(theirs, ours))
            merged.extend(mine.values())
            newest = max((item.day for item in merged), default="")
            self.days = _kept(merged, newest) if newest else []
            self.loaded = True

    def _today(self, day: str) -> TuningDay:
        self.days = _kept(self.days, day)
        if self.days and self.days[-1].day == day:
            return self.days[-1]
        fresh = TuningDay(day)
        self.days.append(fresh)
        self.days = _kept(self.days, day)
        return fresh

    def _observe(self, snapshot: Any, queue: Any, now: float) -> None:
        day = _day_of(now)
        current = self._today(day)
        changes: dict[str, Any] = {}
        tally = None
        if snapshot is not None and getattr(snapshot, "ok", False):
            tally = _tally(getattr(snapshot, "dev_counts", None))
        if tally is not None:
            workers, worker_bytes, typechecks, heavy = tally
            changes["passes"] = current.passes + 1
            changes["workers_most"] = max(current.workers_most, workers)
            changes["workers_bytes"] = max(current.workers_bytes, worker_bytes)
            before = self._typechecks
            if before is not None and typechecks > before:
                started = typechecks - before
                changes["typecheck_runs"] = current.typecheck_runs + started
                # Of a rise from none, the first start had nothing to overlap (X12 of the wave 7
                # fix round): 0 -> 2 is two starts and one overlap; 1 -> 3 is two and two.
                overlapped = started - 1 if before == 0 else started
                if overlapped > 0:
                    changes["typecheck_overlaps"] = current.typecheck_overlaps + overlapped
            self._typechecks = typechecks
            sampled = getattr(snapshot, "sampled_at", now)
            at = float(sampled) if isinstance(sampled, (int, float)) and math.isfinite(sampled) else now
            if _queue_on(queue, at):
                changes["queue_passes"] = current.queue_passes + 1
                if heavy > 0 and getattr(queue, "running", 1) == 0:
                    changes["bypass_passes"] = current.bypass_passes + 1
                    changes["bypass_most"] = max(current.bypass_most, heavy)
        else:
            # A pass that could not be read breaks the chain: the next one is a new baseline.
            self._typechecks = None
        if queue is not None and getattr(queue, "installed", False):
            due = self._runs_at is None or self._runs_day != day or not 0 <= now - self._runs_at < RUNS_EVERY_SECONDS
            if due:
                self._runs_at, self._runs_day = now, day
                start, end = _day_bounds(day)
                try:
                    runs = self._runs_reader(start, end)
                except Exception:  # noqa: BLE001 - a reader that fails leaves the totals as they were
                    runs = None
                if runs is not None:
                    changes["queue_runs"] = int(runs.runs)
                    changes["queue_waits"] = int(runs.waits)
                    changes["queue_wait_longest"] = round(float(runs.longest_wait), 2)
        if changes:
            self.days[-1] = dataclasses.replace(current, **changes)


_DEFAULT: Tuner | None = None
_DEFAULT_LOCK = threading.Lock()


def observe(snapshot: Any, queue: Any, *, now: float, tuner: Tuner | None = None) -> tuple[TuningDay, ...]:
    """Fold one Capacity pass (and the queue read beside it) into the day's counters and return
    every kept day, today's last: what :func:`save` writes and :func:`report` reads.

    The panel's own tuner starts from :func:`load` at its first call; when the file is there
    and cannot be read it starts from nothing, reads again at each call, and its days are not
    saved over the file until it has read it (X13). A snapshot that is not
    ``ok`` or carries no ``dev_counts`` adds no pass: an unread figure is never counted as zero."""
    global _DEFAULT
    if tuner is None:
        with _DEFAULT_LOCK:
            if _DEFAULT is None:
                first = load()
                _DEFAULT = Tuner(first or (), loaded=first is not None)
            elif not _DEFAULT.loaded:
                # The file was there and unread: try again each pass, and take its days in once
                # it reads, before anything is saved over it.
                again = load()
                if again is not None:
                    _DEFAULT.adopt(again)
            tuner = _DEFAULT
    return tuner.observe(snapshot, queue, now)


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


def tuning_path() -> str:
    """``WIDGET_HOME/tuning.json``: beside the panel's other state."""
    return os.path.join(str(WIDGET_HOME), TUNING_FILE)


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _day_from(raw: Any) -> TuningDay | None:
    """One record as written by :func:`save`, or ``None``: only the known keys are read, and a
    record with a field of the wrong shape is dropped whole rather than read in part."""
    if not isinstance(raw, dict):
        return None
    day = raw.get("day")
    if not isinstance(day, str) or not _DAY_RE.fullmatch(day):
        return None
    try:
        _dt.date.fromisoformat(day)
    except ValueError:
        return None
    values: dict[str, Any] = {"day": day}
    for key in _COUNT_FIELDS:
        number = _count(raw.get(key, 0))
        if number is None:
            return None
        values[key] = number
    for key in _QUEUE_FIELDS:
        value = raw.get(key)
        if value is None:
            values[key] = None
            continue
        number = _count(value)
        if number is None:
            return None
        values[key] = number
    longest = raw.get("queue_wait_longest")
    if longest is None:
        values["queue_wait_longest"] = None
    elif isinstance(longest, bool) or not isinstance(longest, (int, float)) or not math.isfinite(longest) or longest < 0:
        return None
    else:
        values["queue_wait_longest"] = float(longest)
    return TuningDay(**values)


def load(path: str | None = None) -> tuple[TuningDay, ...] | None:
    """The kept days, oldest first; ``()`` when there is no file. ``None`` when a file is there
    and could not be read as one this module wrote (no permission, a link, a folder, too large,
    not JSON, another schema): unread, never empty, so nothing is saved over it (X13 of the
    wave 7 fix round). A record of the wrong shape inside a file that reads is dropped alone."""
    target = path or tuning_path()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = os.read(fd, READ_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > READ_MAX_BYTES:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != TUNING_SCHEMA or not isinstance(doc.get("days"), list):
        return None
    days = [item for item in (_day_from(raw_day) for raw_day in doc["days"]) if item is not None]
    if not days:
        return ()
    return tuple(_kept(days, max(item.day for item in days)))


def _record(day: TuningDay) -> dict[str, Any]:
    """The fixed keys of one day, in order. Built field by field so nothing else can ride along."""
    out: dict[str, Any] = {"day": day.day}
    for key in _COUNT_FIELDS + _QUEUE_FIELDS:
        out[key] = getattr(day, key)
    out["queue_wait_longest"] = day.queue_wait_longest
    return out


def save(days: Sequence[TuningDay], path: str | None = None) -> str:
    """Write *days* (the newest :data:`KEEP_DAYS` days) to *path* and return the path.

    A temporary file in the same folder, created 0600, filled, then renamed over the old one, so
    a reader sees the old file or the new one and never a part. Raises ``OSError`` when it
    cannot write; the worker logs that by type and goes on. Without *path* it also raises
    (:class:`TuningUnread`) while the panel's own tuner has not read the file that is there:
    the days it holds are this session's only, and would replace every day the file keeps."""
    if path is None and _DEFAULT is not None and not _DEFAULT.loaded:
        raise TuningUnread("tuning.json is there and could not be read, so it is not written over")
    target = path or tuning_path()
    valid = [item for item in days if isinstance(item, TuningDay) and _DAY_RE.fullmatch(item.day)]
    kept = _kept(valid, max(item.day for item in valid)) if valid else []
    doc = {"schema": TUNING_SCHEMA, "days": [_record(item) for item in kept]}
    data = (json.dumps(doc, separators=(",", ":")) + "\n").encode("utf-8")
    folder = os.path.dirname(os.path.abspath(target))
    fd, tmp = tempfile.mkstemp(prefix="." + TUNING_FILE + ".", suffix=".tmp", dir=folder)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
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


# ---------------------------------------------------------------------------
# What the counters show
# ---------------------------------------------------------------------------


def span(days: Iterable[TuningDay]) -> TuningSpan:
    """*days* taken together: the most at once is the largest, runs and passes are summed, and
    the queue's totals are ``None`` when no day in the span read them. Each date counts once,
    its last record standing (X12 of the wave 7 fix round)."""
    measured = [item for item in _one_per_day(days) if item.passes > 0]
    queued = [item for item in measured if item.queue_passes > 0]
    read = [item for item in measured if item.queue_runs is not None]
    return TuningSpan(
        days=len(measured),
        workers_most=max((item.workers_most for item in measured), default=0),
        workers_bytes=max((item.workers_bytes for item in measured), default=0),
        typecheck_runs=sum(item.typecheck_runs for item in measured),
        typecheck_overlaps=sum(item.typecheck_overlaps for item in measured),
        queue_days=len(queued),
        bypass_passes=sum(item.bypass_passes for item in queued),
        bypass_most=max((item.bypass_most for item in queued), default=0),
        queue_runs=sum(item.queue_runs or 0 for item in read) if read else None,
        queue_waits=sum(item.queue_waits or 0 for item in read) if read else None,
        queue_wait_longest=max((item.queue_wait_longest or 0.0 for item in read), default=0.0) if read else None,
    )


def _days_word(seen: int, of: int) -> str:
    return f"seen on {seen} of {of} days"


def report(days: Iterable[TuningDay]) -> TuningReport:
    """The findings the kept days support. Each habit needs counters of at least
    :data:`MIN_DAYS` days (the queue's, of days the queue was on) and says its own numbers.
    Each date counts once, its last record standing: three copies of one day are one day."""
    kept = tuple(_one_per_day(days))
    measured = [item for item in kept if item.passes > 0]
    findings: list[Finding] = []
    if len(measured) >= MIN_DAYS:
        heavy_days = [item for item in measured if item.workers_most >= WORKERS_FLOOR]
        if heavy_days:
            most = max(item.workers_most for item in measured)
            size = max(item.workers_bytes for item in measured)
            findings.append(
                (
                    "forked_workers",
                    f"Test workers: up to {most} at once, {fmt_size(size)} ({_days_word(len(heavy_days), len(measured))})",
                    "Counted from processes named as a test runner's worker: jest's child process "
                    "and vitest's forked worker.",
                )
            )
        runs = sum(item.typecheck_runs for item in measured)
        overlaps = sum(item.typecheck_overlaps for item in measured)
        if overlaps >= TYPECHECK_OVERLAP_FLOOR:
            overlap_days = sum(1 for item in measured if item.typecheck_overlaps > 0)
            findings.append(
                (
                    "repeated_typechecks",
                    f"Typechecks: {runs} started, {overlaps} while another ran "
                    f"({_days_word(overlap_days, len(measured))})",
                    "Counted in each Capacity pass: a run shorter than a pass can be missed, so these "
                    "are at least the numbers.",
                )
            )
    queued = [item for item in measured if item.queue_passes > 0]
    if len(queued) >= MIN_DAYS:
        bypass_days = [item for item in queued if item.bypass_passes > 0]
        if bypass_days:
            passes = sum(item.bypass_passes for item in queued)
            most = max(item.bypass_most for item in queued)
            findings.append(
                (
                    "queue_bypass",
                    f"Heavy checks outside the queue: in {passes} passes, up to {most} at once "
                    f"({_days_word(len(bypass_days), len(queued))})",
                    "Counted only in passes where the queue was on and held no run while a test or "
                    "typecheck ran: such a run cannot have been queued.",
                )
            )
    return TuningReport(kept, tuple(findings), TUNING_SCHEMA)


def _per_day(total: int, days: int) -> float:
    return total / days if days else 0.0


def compare(before: Iterable[TuningDay], after: Iterable[TuningDay]) -> TuningCompare:
    """The same counters for two spans, side by side. A verdict other than ``too few days`` is
    given only when the later span has at least :data:`MIN_DAYS` measured days (and the earlier
    one has any): a change is never called better from a day or two."""
    first, second = span(before), span(after)
    pairs = (
        ("forked_workers", first.days, float(first.workers_most), second.days, float(second.workers_most)),
        (
            "repeated_typechecks",
            first.days,
            _per_day(first.typecheck_overlaps, first.days),
            second.days,
            _per_day(second.typecheck_overlaps, second.days),
        ),
        (
            "queue_bypass",
            first.queue_days,
            _per_day(first.bypass_passes, first.queue_days),
            second.queue_days,
            _per_day(second.bypass_passes, second.queue_days),
        ),
    )
    verdicts: list[tuple[str, str]] = []
    for key, days_before, value_before, days_after, value_after in pairs:
        if days_after < MIN_DAYS or days_before < 1:
            word = "too few days"
        elif math.isclose(value_after, value_before, rel_tol=0.0, abs_tol=1e-9):
            word = "no change"
        elif value_after < value_before:
            word = "better"
        else:
            word = "worse"
        verdicts.append((key, word))
    return TuningCompare(first, second, tuple(verdicts), TUNING_SCHEMA)
