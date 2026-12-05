"""Worktrees on a thread of their own: the slow job of ``SPEC-CAPACITY.md`` section 14.6.

The engine (:class:`cc_usage_widget.worktrees.WorktreeEngine`) is not thread-safe, and a
first full read of a real Mac took 242 s of slices (``.research/probes/worktrees-dry-run.txt``).
Run on the worker, that would hold every switch and every Stop behind it. So:

* One daemon thread, :class:`WorktreeJob`, is the ONLY code that touches its engine: it
  discovers, reads slices, judges, moves and resolves folders for Finder. The worker never
  calls the engine; it hands the job requests and receives :class:`WorktreeNews` back.
* What the job learns goes to the worker through the worker's OWN command queue (the
  *hand_off* callable), so the worker thread stays the only publisher of a snapshot.
* Cadence: discovery every :data:`DISCOVER_SECONDS`; slices back to back while the snapshot is
  partial and each slice reads or judges more rows than the one before; a partial slice that
  made no such progress (a row that can never be read keeps it partial) waits
  :data:`PARTIAL_BACKOFF_SECONDS`, so nothing spins the thread; one cheap slice every
  :data:`SLICE_SECONDS` once it is complete. A request that arrives before the first discovery
  waits for one, so a confirmed move is never refused as gone by an engine that has looked
  nowhere yet. The live sessions' folders go to the engine before every slice and every move,
  so rule 8 at the click reads the sessions of now, not of the last discovery. A snapshot goes to the
  worker for a publish only when what a person can see moved (:func:`display_key`: a count,
  a state, the offer, the trashed list); a partial one at most every
  :data:`PARTIAL_HANDOFF_SECONDS`, since a first read changes a row on nearly every slice and
  a publish is a full menu rebuild. An unchanged one goes quietly at most every
  :data:`QUIET_HANDOFF_SECONDS`, to be stored and drawn by the next publish, so "read at"
  stays honest without a rebuild of its own.
* Where the Trash put each folder outlives one engine: after every move and put back the job
  hands the worker the engine's records (:attr:`WorktreeNews.carry`), and the next job the
  worker starts (the switch off and on, a new root, a dead job) gives them to its own engine.
  They hold paths: never published, never logged, not part of :func:`display_key`.
* Nothing here raises into the panel. A failing step is one log line per failing streak, by
  exception type only (a message could carry a path), and the next try waits for the slow
  cadence, never a hot loop.
* Paths stay on this thread. :class:`UnloggedPath` carries a folder to the AppKit thread for
  Finder and formats as words, not as the path, in any log line that prints it.

Standard library only, like the engine it drives.
"""

from __future__ import annotations

import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import worktrees_trash
from .capacity import fmt_size
from .worktrees import EVIDENCE_NOT_READ

DISCOVER_SECONDS = 600.0
"""Discovery every ten minutes (SPEC 14.6): sessions' folders and every process's folder."""
SLICE_SECONDS = 60.0
"""One cheap slice a minute once a full read is complete: cached rows cost a stat each."""
SLICE_BUDGET_SECONDS = 2.0
"""Each slice's budget (SPEC 14.6); the engine also bounds each git call at 10 s."""
PARTIAL_HANDOFF_SECONDS = 10.0
"""While the snapshot is partial, a changed one is handed to the worker at most this often.
A change of the offer or the trashed list goes at once, and so does the complete one."""
QUIET_HANDOFF_SECONDS = 300.0
"""An unchanged snapshot is handed over, to be stored without a publish, at most this often."""
PARTIAL_BACKOFF_SECONDS = 10.0
"""A partial slice that read and judged no more rows than the one before waits this long for
the next: a row that can never be read keeps every snapshot partial, and back-to-back slices
over it would hold a core at full load for nothing."""

NOTE_MARKER = "Could not move"
"""Every line that tells a person a move they confirmed was refused or failed starts with
this (the twin of ``CAPACITY_STOP_NOTE_MARKER``): the next trash or put back replaces them."""
NOTE_SECONDS = 300.0
"""How long such a line stays in the menu's problem lines: told once, then it goes."""

_REQUESTS = ("trash", "put_back", "reveal", "adopt")


@dataclass(frozen=True)
class WorktreeNews:
    """What the job hands the worker. Holds no path.

    ``snapshot`` is a :class:`~cc_usage_widget.worktrees.WorktreeSnapshot`, or ``None`` when
    only ``told`` is news. ``publish`` False means store it for the next publish. ``told`` is
    ``None`` for a plain slice; after a trash or a put back it is the lines to show (possibly
    none), which replace the earlier ones.

    ``carry`` is ``None`` except after a trash or a put back: then it is the engine's opaque
    records of what it put in the Trash (``export_trashed``), for the worker to give the next
    job it starts. They hold paths, so the field is out of ``repr`` and of equality, the worker
    keeps it apart from every snapshot, and nothing logs it."""

    generation: int
    snapshot: Any = None
    publish: bool = True
    told: tuple[str, ...] | None = None
    carry: tuple[Any, ...] | None = field(default=None, repr=False, compare=False)


class UnloggedPath(str):
    """A folder for Finder that does not print itself.

    ``str(p)`` is the path (Finder needs it); ``f"{p}"`` and ``repr(p)`` are the words below,
    so the reveal helper's own log line ("reveal suppressed ...: {path}") names no folder.
    ``parent`` is the folder above, which the helper roots Finder's window at."""

    _WORDS = "a worktree folder"

    def __format__(self, spec: str) -> str:
        return format(self._WORDS, spec)

    def __repr__(self) -> str:
        return self._WORDS

    @property
    def parent(self) -> str:
        return os.path.dirname(str.__str__(self)) or str.__str__(self)


def _drawn_size(size: Any) -> str | None:
    """A size as the menu words it (``capacity.fmt_size``), or ``None`` when none was read."""
    return None if size is None else fmt_size(int(size))


def display_key(snapshot: Any) -> tuple[Any, ...] | None:
    """What a person can see change: counts, states, the offer, the trashed list.

    Not ``read_at``, ages or the "changed N min ago" words: those move every slice and are
    stored for the next publish instead. An offered row's size is keyed as the menu draws it
    (``fmt_size``, 0.1 GB steps from 1 GB up), and so is the offered rows' total the size line
    draws: a size walk adds bytes on every slice, and a rebuild for bytes nobody can see is a
    rebuild for nothing. ``None`` for no snapshot."""
    if snapshot is None:
        return None
    rows = tuple(getattr(snapshot, "items", ()) or ())
    items = tuple(
        (w.token, w.repo, w.name, w.maker, w.state, w.changes, w.ahead, w.offered, w.refusal,
         _drawn_size(w.size_min) if w.offered else None, w.size_partial if w.offered else False)
        for w in rows
    )
    known = [int(w.size_min) for w in rows if w.offered and w.size_min is not None]
    total = fmt_size(sum(known)) if known else None
    trashed = tuple((t.token, t.repo, t.name) for t in getattr(snapshot, "trashed", ()) or ())
    return (bool(getattr(snapshot, "ok", False)), getattr(snapshot, "repos", 0),
            tuple(getattr(snapshot, "sources", ()) or ()), bool(getattr(snapshot, "partial", False)),
            tuple(getattr(snapshot, "notes", ()) or ()), items, total, trashed)


def _backlog(snapshot: Any) -> tuple[int, int]:
    """How many rows are not read yet, and how many are read but not judged yet: what a
    partial slice has left. A row read but not judged moves from the first count to the second,
    which is progress as much as a row that leaves both."""
    unread = unjudged = 0
    for w in getattr(snapshot, "items", ()) or ():
        if w.evidence == EVIDENCE_NOT_READ:
            unread += 1
        elif w.state == "merged" and w.maker == "claude_code" and not w.offered and not w.refusal:
            unjudged += 1  # the engine sets an offer or a refusal on every row it has judged
    return unread, unjudged


def _offer_key(snapshot: Any) -> tuple[Any, ...]:
    """The part of :func:`display_key` that is never held back: what can go, and what went."""
    if snapshot is None:
        return ()
    offered = tuple(sorted(w.token for w in getattr(snapshot, "items", ()) or () if w.offered))
    trashed = tuple(t.token for t in getattr(snapshot, "trashed", ()) or ())
    return offered, trashed


def note_line(result: Any, where: str) -> str:
    """One problem line for a move the person confirmed and that did not happen: the
    repository and folder names and a fixed sentence. Never a path, never an exception's text."""
    label = " · ".join(part for part in (result.repo, result.name) if part) or "a worktree"
    message = result.message or worktrees_trash.refusal_sentence(result.refusal)
    return f"{NOTE_MARKER} {label[:64]} {where}: {message}"


class WorktreeJob:
    """The engine's own thread (SPEC 14.6). See the module docstring for the rules.

    *engine_factory* builds the engine ON this thread. *process_dirs* returns every
    process's working folder, read at that moment (``None`` or an empty list when it cannot).
    *hand_off* takes a :class:`WorktreeNews`; the worker passes its own ``submit``. *reveal*
    receives an :class:`UnloggedPath`. *trasher* and *mover* are the seams of
    :mod:`worktrees_trash`: ``None`` gives its own behaviour, which moves nothing under
    ``CC_USAGE_WIDGET_NO_REVEAL``. *clock* is monotonic. *carry* is the last job's
    ``export_trashed`` records, given to this job's engine as soon as it is built."""

    def __init__(
        self,
        *,
        engine_factory: Callable[[], Any],
        hand_off: Callable[[WorktreeNews], None],
        process_dirs: Callable[[], Iterable[str | None] | None],
        log: Callable[[str], None],
        generation: int = 0,
        reveal: Callable[[UnloggedPath], None] | None = None,
        trasher: worktrees_trash.Trasher | None = None,
        mover: worktrees_trash.Mover | None = None,
        clock: Callable[[], float] = time.monotonic,
        slice_budget: float = SLICE_BUDGET_SECONDS,
        carry: tuple[Any, ...] = (),
    ) -> None:
        self._factory = engine_factory
        self._hand_off = hand_off
        self._process_dirs = process_dirs
        self._log = log
        self.generation = int(generation)
        self._reveal = reveal
        self._trasher = trasher
        self._mover = mover
        self._clock = clock
        self._budget = float(slice_budget)
        self._engine: Any = None
        self._sessions: tuple[str, ...] = ()
        self._requests: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._next_discover = 0.0
        self._next_slice = 0.0
        self._handed_key: tuple[Any, ...] | None = None
        self._handed: Any = None
        self._handed_at = float("-inf")
        self._failing: str | None = None
        self._carry: tuple[Any, ...] = tuple(carry or ())
        self._discovered = False
        """Whether a discovery has run: a move before one would find an engine that knows no folder."""
        self._backlog: tuple[int, int] | None = None
        """:func:`_backlog` of the last partial slice; ``None`` after a complete one."""

    # -- the worker's side (any thread) ------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="cc-usage-worktrees", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 0.0) -> bool:
        """Ask the thread to end after what it is doing; wait up to *timeout*. Safe twice.
        Returns whether it is gone (a slice in progress ends within its budget)."""
        self._stop.set()
        self._requests.put(("__stop__", None))
        thread = self._thread
        if thread is None:
            return True
        if timeout > 0 and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        return not thread.is_alive()

    @property
    def alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stop.is_set()

    def set_sessions(self, dirs: Iterable[Any]) -> None:
        """The live sessions' folders, for the next discovery. One tuple assignment: the job
        reads whichever tuple is there when it discovers."""
        self._sessions = tuple(d for d in dirs if isinstance(d, str) and d)

    def request(self, name: str, payload: Any) -> None:
        """Queue ``trash`` (a tuple of tokens), ``put_back`` or ``reveal`` (one token)."""
        self._requests.put((name, payload))

    # -- this thread --------------------------------------------------------

    def _run(self) -> None:
        due = 0.0
        while not self._stop.is_set():
            wait = due - self._clock()
            try:
                item = self._requests.get(timeout=wait) if wait > 0 else self._requests.get_nowait()
            except queue.Empty:
                item = None
            if self._stop.is_set() or (item is not None and item[0] == "__stop__"):
                break
            if item is not None:
                self.handle(*item)
                due = min(self._next_discover, self._next_slice)
                continue
            due = self.step(self._clock())
        self._engine = None  # its memory goes with the thread

    def step(self, now: float) -> float:
        """Do what is due at *now* (discover, one slice), hand over what moved, and return when
        the next step is due. Never raises."""
        try:
            engine = self._ensure_engine()
            if now >= self._next_discover:
                self._discover(engine, now)
            if now >= self._next_slice:
                self._next_slice = now + SLICE_SECONDS
                engine.set_session_dirs(self._sessions)
                snapshot = engine.read_slice(self._budget)
                self._pace(snapshot, now)
                self._consider(snapshot, now)
            self._recovered()
        except Exception as exc:  # noqa: BLE001 - never into the panel; see the docstring
            self._failed(exc)
            self._next_slice = max(self._next_slice, now + SLICE_SECONDS)
            if self._engine is None:  # the engine could not be built: try again at the slow pace
                self._next_discover = max(self._next_discover, now + SLICE_SECONDS)
        return min(self._next_discover, self._next_slice)

    def handle(self, name: str, payload: Any) -> None:
        """Run one request from the worker. Never raises."""
        try:
            if name == "reveal":
                self._do_reveal(str(payload))
            elif name in ("trash", "put_back"):
                tokens = tuple(payload) if name == "trash" else (str(payload),)
                self._do_move(name, tokens)
            elif name == "adopt":
                self._do_adopt(payload)
            else:
                self._log("worktrees: ignored an unknown request")
            self._recovered()
        except Exception as exc:  # noqa: BLE001 - never into the panel
            self._failed(exc)

    def _ensure_engine(self) -> Any:
        """The engine, built on first use; the last job's Trash records go to it at once, so
        Put back still works for a folder an earlier engine moved."""
        if self._engine is None:
            self._engine = self._factory()
            carry, self._carry = self._carry, ()
            try:
                self._engine.import_trashed(carry)
            except Exception as exc:  # noqa: BLE001 - the engine still serves; one log line
                self._failed(exc)
        return self._engine

    def _discover(self, engine: Any, now: float) -> None:
        """One discovery. A failing one is not retried before the slow cadence."""
        self._next_discover = now + DISCOVER_SECONDS
        self._next_slice = now + SLICE_SECONDS
        dirs = self._process_dirs()
        engine.discover(self._sessions, list(dirs or ()))
        self._discovered = True
        self._next_slice = now

    def _ensure_discovered(self, engine: Any) -> None:
        """Before a request on a job that has not discovered yet (a job just started by the
        command itself): discover once, so the engine knows the folder it is asked about. A
        discovery that fails is one log line; the request then gets the engine's own verdict,
        which refuses (nothing moves on what could not be read)."""
        if self._discovered:
            return
        try:
            self._discover(engine, self._clock())
        except Exception as exc:  # noqa: BLE001 - see the docstring
            self._failed(exc)

    def _pace(self, snapshot: Any, now: float) -> None:
        """After a slice: a partial one that read or judged more is followed at once; one that
        made no progress (the same :func:`_backlog` as the partial slice before) waits
        :data:`PARTIAL_BACKOFF_SECONDS`. A complete one leaves the slow cadence alone."""
        if not bool(getattr(snapshot, "partial", False)):
            self._backlog = None
            return
        backlog = _backlog(snapshot)
        progressed = backlog != self._backlog
        self._backlog = backlog
        self._next_slice = now if progressed else now + PARTIAL_BACKOFF_SECONDS

    def _do_move(self, name: str, tokens: tuple[str, ...]) -> None:
        """One folder at a time; one log line each (inside :mod:`worktrees_trash`); a refusal or
        a failure after the person's yes is told once; then a fresh slice, so the row moves."""
        engine = self._ensure_engine()
        self._ensure_discovered(engine)
        told: list[str] = []
        for token in tokens:
            if self._stop.is_set():
                break  # a job that was told to stop moves nothing more
            engine.set_session_dirs(self._sessions)  # rule 8 at the click reads the sessions of now
            if name == "trash":
                result = worktrees_trash.trash(token, engine=engine, trasher=self._trasher, log=self._log)
                where = "to the Trash"
            else:
                result = worktrees_trash.put_back(token, engine=engine, mover=self._mover, log=self._log)
                where = "back"
            if result.outcome in (worktrees_trash.OUTCOME_REFUSED, worktrees_trash.OUTCOME_FAILED):
                told.append(note_line(result, where))
        carry = None
        try:
            carry = tuple(engine.export_trashed())
        except Exception as exc:  # noqa: BLE001 - the lines are still told
            self._failed(exc)
        snapshot = None
        try:
            engine.set_session_dirs(self._sessions)
            snapshot = engine.read_slice(self._budget)
        except Exception as exc:  # noqa: BLE001 - the lines are still told
            self._failed(exc)
        now = self._clock()
        self._hand(snapshot, now, publish=True, told=tuple(told), carry=carry)
        if snapshot is not None:
            self._pace(snapshot, now)

    def _do_adopt(self, records: Any) -> None:
        """Take the Trash records of a job this one replaced while it was still moving a folder,
        so Put back is offered for that folder too. They hold paths: nothing of them is logged."""
        engine = self._ensure_engine()
        engine.import_trashed(tuple(records or ()))
        self._ensure_discovered(engine)
        engine.set_session_dirs(self._sessions)
        snapshot = engine.read_slice(self._budget)
        now = self._clock()
        self._hand(snapshot, now, publish=True, carry=tuple(engine.export_trashed()))
        self._pace(snapshot, now)

    def _do_reveal(self, token: str) -> None:
        engine = self._ensure_engine()
        self._ensure_discovered(engine)
        # Only a folder that is where git has it: one in the Trash or gone has nothing to show.
        path = engine.reveal_path_of(token)
        if not path or self._reveal is None:
            self._log("worktrees: nothing to show for that folder (unknown, gone or in the Trash)")
            return
        self._reveal(UnloggedPath(path))

    def _consider(self, snapshot: Any, now: float) -> None:
        key = display_key(snapshot)
        if key != self._handed_key:
            held = (
                self._handed_key is not None
                and bool(getattr(snapshot, "partial", False))
                and _offer_key(snapshot) == _offer_key(self._handed)
                and now - self._handed_at < PARTIAL_HANDOFF_SECONDS
            )
            if not held:
                self._hand(snapshot, now, publish=True)
        elif now - self._handed_at >= QUIET_HANDOFF_SECONDS:
            self._hand(snapshot, now, publish=False)

    def _hand(self, snapshot: Any, now: float, *, publish: bool, told: tuple[str, ...] | None = None,
              carry: tuple[Any, ...] | None = None) -> None:
        if snapshot is not None:
            self._handed_key, self._handed, self._handed_at = display_key(snapshot), snapshot, now
        try:
            self._hand_off(WorktreeNews(self.generation, snapshot, publish, told, carry))
        except Exception as exc:  # noqa: BLE001
            self._failed(exc)

    def _failed(self, exc: BaseException) -> None:
        kind = type(exc).__name__
        if self._failing is None:
            self._log(f"worktrees job failed: {kind}")
        self._failing = kind

    def _recovered(self) -> None:
        if self._failing is not None:
            self._log("worktrees job recovered")
            self._failing = None
