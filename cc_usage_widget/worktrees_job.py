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

import json
import os
import queue
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable

from . import worktrees_trash
from .capacity import fmt_size
from .worktrees import (
    EVIDENCE_NOT_READ,
    JUDGED_STATES,
    SIZE_PERIOD_SECONDS,
    SIZE_STEP_SECONDS,
    WORKTREE_TIERS,
)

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

_REQUESTS = ("trash", "put_back", "reveal", "adopt", "trash_stop")

MOVING_HANDOFF_SECONDS = 1.0
"""While a batch moves, its progress (``moving=(done, total)``) is handed over at most this often
(SPEC 15.4)."""
SIZE_HANDOFF_SECONDS = 60.0
"""A snapshot whose only visible change is a drawn size is handed over at most this often: a
size walk reaches every row now (SPEC 15.5), and a publish is a full menu rebuild."""
SIZES_SAVE_SECONDS = 60.0
"""``worktree_sizes.json`` is written at most this often, and when the job ends."""
SIZES_SCHEMA = "cc-usage.worktree-sizes/1"
SIZES_FILE = "worktree_sizes.json"
"""The size cache in the data home (SPEC 15.5): per token a hashed key, bytes, entries and the
time; and one row per ``.ccd-trash`` folder with a finished figure (SPEC 18.2), named
``aside:<mark>`` in the same shape, its mark a hash of the folder's own device, inode and
modification time. No path, no repository or folder name, no branch."""
_SIZES_MAX_BYTES = 4 * 1024 * 1024


def batch_tier(allow: tuple[str, ...] | None) -> str:
    """The group a batch belongs to, for the surfaces that draw its progress: an ask that keeps
    14.5's rule (no allow) moves only offered folders, which are all ``safe``; an ask of one tier
    is that tier; one that names several has no single group (empty)."""
    if allow is None:
        return "safe"
    tiers = tuple(allow)
    return tiers[0] if len(tiers) == 1 else ""


@dataclass(frozen=True)
class TrashAsk:
    """What the person agreed to move (SPEC 15.4): these tokens, while each is still in one of
    the tiers *allow* names. ``work`` is honoured only for an ask of exactly one token: a folder
    that holds work goes one at a time, after a sheet about that folder.

    ``allow=None`` is the rule of SPEC 14.5, unchanged: each folder moves only while all ten
    rules hold (offered). That is what a bare tuple of tokens means, since the sheet in front of
    it (``themes.worktree_trash_sheet``) told the person each folder is clean and merged."""

    tokens: tuple[str, ...]
    allow: tuple[str, ...] | None = ("safe",)
    expect_created: Any = worktrees_trash.NO_STAMP
    """The stamp of the row that was drawn, for an ask of exactly one token: its
    :attr:`worktrees.Worktree.created` (``None`` when that was not read, which refuses the move).
    The move refuses ``changed`` when the folder now registered under the token was made at
    another time (``worktrees_trash.trash``). :data:`worktrees_trash.NO_STAMP` for a group's move."""


def trash_ask(payload: Any) -> TrashAsk | None:
    """*payload* as a :class:`TrashAsk`, or ``None`` when it is not one. A bare tuple of tokens
    means ``allow=None``: the rule of SPEC 14.5, so the menu's "move what may go" moves a folder
    only while it is still offered, never on its tier alone (a ``safe`` folder need not be
    merged). Only an explicit :class:`TrashAsk` carries tiers. Tokens are strings, each kept
    once in order; ``allow`` is put in the order of ``WORKTREE_TIERS``; ``work`` is dropped from
    an ask of more than one token, and an ask left with no tier is not one. A stamp
    (``expect_created``) belongs to an ask of one token: on an ask of several, or of another
    shape than :func:`worktrees_trash.stamp_ok` takes, the ask is not one. The worker and the
    job read a payload with this one function, so they cannot read one two ways."""
    stamp = worktrees_trash.NO_STAMP
    if isinstance(payload, TrashAsk):
        tokens, allow, stamp = payload.tokens, payload.allow, payload.expect_created
    elif isinstance(payload, tuple):
        tokens, allow = payload, None
    else:
        return None
    if not isinstance(tokens, tuple) or not tokens or not all(isinstance(t, str) and t for t in tokens):
        return None
    tokens = tuple(dict.fromkeys(tokens))
    if not worktrees_trash.stamp_ok(stamp) or (stamp is not worktrees_trash.NO_STAMP and len(tokens) != 1):
        return None
    if allow is None:
        return TrashAsk(tokens, None, stamp)
    tiers = worktrees_trash.allowed_tiers(allow)
    if tiers is None:
        return None
    if len(tokens) != 1:
        tiers = tuple(t for t in tiers if t != "work")
    if not tiers:
        return None
    return TrashAsk(tokens, tiers, stamp)


def load_sizes(engine: Any, path: str, log: Callable[[str], None] | None = None) -> bool:
    """Give *engine* what the size file at *path* holds (``import_sizes``); read only, never
    written here. Returns whether the file was read and understood. A file that is missing is
    nothing to load; one that cannot be read or understood is one log line (by exception type,
    never a path), and every size is walked again. The panel's job and ``bswap worktrees`` read
    the file with this one function, so a command run does not walk again what the panel has
    measured."""
    adopt = getattr(engine, "import_sizes", None)
    if not path or adopt is None:
        return False
    say = log or (lambda _line: None)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_SIZES_MAX_BYTES + 1)
    except FileNotFoundError:
        return False
    except OSError as exc:
        say(f"worktrees: the size file could not be read ({type(exc).__name__})")
        return False
    try:
        if len(raw) > _SIZES_MAX_BYTES:
            raise ValueError("too large")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("schema") != SIZES_SCHEMA:
            raise ValueError("another shape")
        rows = data.get("rows")
        adopt(rows if isinstance(rows, dict) else {})
    except Exception as exc:  # noqa: BLE001 - a broken file is sizes not walked yet
        say(f"worktrees: the size file was not understood ({type(exc).__name__})")
        return False
    return True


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


def _drawn_total(rows: Iterable[Any]) -> str | None:
    known = [int(w.size_min) for w in rows if getattr(w, "size_min", None) is not None]
    return fmt_size(sum(known)) if known else None


def _size_key(snapshot: Any) -> tuple[Any, ...]:
    """The drawn sizes: each row's figure as the menu words it (``fmt_size``, 0.1 GB steps from
    1 GB up), whether it is partial, the offered rows' total, each tier's total, and whether
    sizes are still being measured. Raw bytes are never keyed: a walk adds bytes every pass."""
    rows = tuple(getattr(snapshot, "items", ()) or ())
    per_row = tuple((w.token, _drawn_size(w.size_min), bool(w.size_partial)) for w in rows)
    offered = _drawn_total(w for w in rows if w.offered)
    tiers = tuple(_drawn_total(w for w in rows if getattr(w, "tier", "") == tier) for tier in WORKTREE_TIERS)
    aside = getattr(snapshot, "aside", None)
    aside_drawn = None if aside is None else (_drawn_size(aside.size_min), bool(aside.partial))
    return per_row, offered, tiers, int(getattr(snapshot, "sizes_left", 0) or 0) > 0, aside_drawn


def _main_key(snapshot: Any) -> tuple[Any, ...]:
    rows = tuple(getattr(snapshot, "items", ()) or ())
    items = tuple(
        (w.token, w.repo, w.name, w.maker, w.state, w.changes, w.ahead, w.offered, w.refusal,
         getattr(w, "tier", ""), getattr(w, "on_branch", None), getattr(w, "local_count", 0))
        for w in rows
    )
    trashed = tuple((t.token, t.repo, t.name) for t in getattr(snapshot, "trashed", ()) or ())
    return (bool(getattr(snapshot, "ok", False)), getattr(snapshot, "repos", 0),
            tuple(getattr(snapshot, "sources", ()) or ()), bool(getattr(snapshot, "partial", False)),
            tuple(getattr(snapshot, "notes", ()) or ()), items, trashed, getattr(snapshot, "moving", None),
            getattr(snapshot, "moving_tier", ""), tuple(getattr(snapshot, "last_batch", ()) or ()),
            getattr(snapshot, "last_batch_tier", ""), _aside_count(snapshot))


def _aside_count(snapshot: Any) -> int | None:
    """How many folders the ``.ccd-trash`` line counts (SPEC 18.2), ``None`` with no line."""
    aside = getattr(snapshot, "aside", None)
    return None if aside is None else int(aside.count)


def _sizes_due(snapshot: Any) -> bool:
    """Whether a size walk has more to do: rows left, or a ``.ccd-trash`` figure still moving."""
    aside = getattr(snapshot, "aside", None)
    return int(getattr(snapshot, "sizes_left", 0) or 0) > 0 or bool(aside is not None and aside.partial)


def display_key(snapshot: Any) -> tuple[Any, ...] | None:
    """What a person can see change: counts, states, tiers, the offer, the trashed list, a batch's
    progress, and the sizes as drawn (:func:`_size_key`).

    Not ``read_at``, ages or the "changed N min ago" words: those move every slice and are
    stored for the next publish instead. ``None`` for no snapshot."""
    if snapshot is None:
        return None
    return _main_key(snapshot), _size_key(snapshot)


def _backlog(snapshot: Any) -> tuple[int, int]:
    """How many rows are not read yet, and how many are read but not judged yet: what a
    partial slice has left. A row read but not judged moves from the first count to the second,
    which is progress as much as a row that leaves both."""
    unread = unjudged = 0
    for w in getattr(snapshot, "items", ()) or ():
        if w.evidence == EVIDENCE_NOT_READ:
            unread += 1
        elif w.state in JUDGED_STATES and not w.offered and not w.refusal:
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


def _session_item(item: Any) -> Any:
    """*item* as the engine takes a session (a non-empty folder, or a ``(folder, start)`` pair
    whose folder is a non-empty string), or ``None``."""
    if isinstance(item, str):
        return item or None
    if isinstance(item, (tuple, list)) and len(item) == 2 and isinstance(item[0], str) and item[0]:
        return (item[0], item[1])
    return None


class WorktreeJob:
    """The engine's own thread (SPEC 14.6). See the module docstring for the rules.

    *engine_factory* builds the engine ON this thread. *process_dirs* returns every
    process's working folder, read at that moment (``None`` or an empty list when it cannot).
    *hand_off* takes a :class:`WorktreeNews`; the worker passes its own ``submit``. *reveal*
    receives an :class:`UnloggedPath`. *trasher* and *mover* are the seams of
    :mod:`worktrees_trash`: ``None`` gives its own behaviour, which moves nothing under
    ``CC_USAGE_WIDGET_NO_REVEAL``. *clock* is monotonic. *carry* is the last job's
    ``export_trashed`` records, given to this job's engine as soon as it is built.

    *hold* says, when called on this thread, whether the Mac's answer for memory is "no" right
    now; while it does, no size is walked (SPEC 15.5). It must answer at once and never block.
    *sizes_path* is ``worktree_sizes.json`` in the data home: read when the engine is built,
    written at most every :data:`SIZES_SAVE_SECONDS` and when the job ends; ``None`` keeps
    sizes in memory only."""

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
        hold: Callable[[], bool] | None = None,
        sizes_path: str | None = None,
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
        self._sessions: tuple[Any, ...] = ()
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
        self._hold = hold
        self._sizes_path = sizes_path
        self._next_size = float("-inf")
        """When the next size walk may start: at most 2 s of walking in any 10 s."""
        self._saved_sizes: Any = None
        self._saved_at = float("-inf")
        self._lock = threading.Lock()
        self._asked = 0
        """How many trash asks were queued; each carries its number."""
        self._stop_upto = 0
        """``trash_stop`` ends every batch whose number is at most this, after the folder in hand."""
        self._last_batch: tuple[str, tuple[str, ...]] = ("", ())
        """The group and tokens of the last batch this job ran: stamped on every snapshot it hands over."""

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
        """The live sessions, for the next discovery, slice and move: ``(folder, start)`` pairs
        from the session registry (SPEC 17.6 reads the start: whether the session predates a
        worktree), or bare folders, which the engine reads as sessions of unknown start. Handed
        on as given; an item with no folder is dropped. One tuple assignment: the job reads
        whichever tuple is there when it discovers."""
        self._sessions = tuple(item for item in map(_session_item, dirs) if item is not None)

    def request(self, name: str, payload: Any) -> None:
        """Queue ``trash`` (a :class:`TrashAsk`, or a tuple of tokens: the rule of 14.5),
        ``put_back`` or ``reveal`` (one token). ``trash_stop`` is not queued: a batch holds this
        thread, so the stop is a mark it reads before each folder, and it ends every batch asked
        for so far after the folder in hand (SPEC 15.4)."""
        if name == "trash_stop":
            with self._lock:
                self._stop_upto = self._asked
            return
        if name == "trash":
            with self._lock:
                self._asked += 1
                payload = (self._asked, payload)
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
        if self._engine is not None:
            self._save_sizes(self._engine, self._clock(), force=True)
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
                self._walk_sizes(engine, now)
                snapshot = engine.read_slice(self._budget)
                self._pace(snapshot, now)
                self._consider(snapshot, now)
                if _sizes_due(snapshot) and not self._held():
                    # Sizes still to walk: come back when the next walk may start.
                    self._next_slice = min(self._next_slice, max(now, self._next_size))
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
            elif name == "trash":
                number, ask = payload if isinstance(payload, tuple) and len(payload) == 2 and isinstance(
                    payload[0], int) and not isinstance(payload[1], int) else (0, payload)
                self._do_trash(number, ask)
            elif name == "put_back":
                self._do_move("put_back", (str(payload),))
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
            self._load_sizes(self._engine)
        return self._engine

    # -- sizes (SPEC 15.5) ----------------------------------------------------

    def _held(self) -> bool:
        """Whether the Mac's answer for memory is "no" now. A hold that fails holds: a size walk
        is the one thing here that can wait."""
        if self._hold is None:
            return False
        try:
            return bool(self._hold())
        except Exception:  # noqa: BLE001 - see the docstring
            return True

    def _walk_sizes(self, engine: Any, now: float) -> None:
        """One size walk of at most :data:`SIZE_STEP_SECONDS`, when the last one started at least
        :data:`SIZE_PERIOD_SECONDS` ago and ended at least 8 s ago (so a walk that overran its
        budget still leaves 2 s in any 10 s), and never while :meth:`_held`."""
        walk = getattr(engine, "walk_sizes", None)
        if walk is None or now < self._next_size or self._held():
            return
        started = self._clock()
        try:
            walk(SIZE_STEP_SECONDS)
        finally:
            ended = self._clock()
            self._next_size = max(started + SIZE_PERIOD_SECONDS, ended + SIZE_PERIOD_SECONDS - SIZE_STEP_SECONDS)
        self._save_sizes(engine, ended)

    def _load_sizes(self, engine: Any) -> None:
        """Give the engine what the size file holds (:func:`load_sizes`)."""
        if self._sizes_path and load_sizes(engine, self._sizes_path, self._log):
            try:
                self._saved_sizes = engine.export_sizes()
            except Exception as exc:  # noqa: BLE001 - the next save writes the file again
                self._log(f"worktrees: the size file was not understood ({type(exc).__name__})")

    def _save_sizes(self, engine: Any, now: float, *, force: bool = False) -> None:
        """Write the size file when what the engine measured changed, at most every
        :data:`SIZES_SAVE_SECONDS` (or now, when *force*). Atomic: a temporary file in the same
        folder, then a rename over the old one. Mode 0600. One log line by exception type when it
        fails; never a path."""
        export = getattr(engine, "export_sizes", None)
        if not self._sizes_path or export is None:
            return
        if not force and now - self._saved_at < SIZES_SAVE_SECONDS:
            return
        try:
            rows = export()
            if rows == self._saved_sizes:
                return
            text = json.dumps({"schema": SIZES_SCHEMA, "rows": rows}, sort_keys=True)
            temp = f"{self._sizes_path}.tmp.{os.getpid()}"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(temp, self._sizes_path)
            self._saved_sizes, self._saved_at = rows, now
        except Exception as exc:  # noqa: BLE001 - sizes stay in memory
            self._saved_at = now
            self._log(f"worktrees: the size file could not be written ({type(exc).__name__})")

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

    def _do_trash(self, number: int, payload: Any) -> None:
        ask = trash_ask(payload)
        if ask is None:
            self._log("worktrees: ignored a malformed trash request")
            return
        self._do_move("trash", ask.tokens, allow=ask.allow, number=number, expect_created=ask.expect_created)

    def _stopped(self, number: int) -> bool:
        with self._lock:
            return number > 0 and number <= self._stop_upto

    def _progress(self, done: int, total: int, last: float, *, first: bool = False, tier: str = "") -> float:
        """Hand over the last snapshot with ``moving=(done, total)`` and the batch's group, at most
        every :data:`MOVING_HANDOFF_SECONDS` (the first at once). Returns when it last went."""
        now = self._clock()
        if total < 2 or self._handed is None or (not first and now - last < MOVING_HANDOFF_SECONDS):
            return last
        try:
            snapshot = replace(self._handed, moving=(done, total), moving_tier=tier)
        except Exception:  # noqa: BLE001 - a snapshot of another shape gets no progress
            return last
        self._hand(snapshot, now, publish=True)
        return now

    def _do_move(self, name: str, tokens: tuple[str, ...], *, allow: tuple[str, ...] | None = None,
                 number: int = 0, expect_created: Any = worktrees_trash.NO_STAMP) -> None:
        """One folder at a time; one log line each (inside :mod:`worktrees_trash`); a refusal or
        a failure after the person's yes is told once; then a fresh slice, so the row moves.
        A batch of two or more hands over its progress, and ends after the folder in hand when
        ``trash_stop`` asks it to. *expect_created* is a single folder's stamp
        (:attr:`TrashAsk.expect_created`), handed to the move as it came."""
        engine = self._ensure_engine()
        self._ensure_discovered(engine)
        told: list[str] = []
        total = len(tokens)
        tier = batch_tier(allow)
        if name == "trash":
            self._last_batch = (tier, tuple(tokens))
        last = self._progress(0, total, float("-inf"), first=True, tier=tier) if name == "trash" else float("-inf")
        for done, token in enumerate(tokens):
            if self._stop.is_set():
                break  # a job that was told to stop moves nothing more
            if name == "trash" and self._stopped(number):
                self._log(f"worktrees: the move was stopped after {done} of {total}")
                break
            engine.set_session_dirs(self._sessions)  # rule 8 at the click reads the sessions of now
            if name == "trash":
                result = worktrees_trash.trash(token, engine=engine, allow=allow, trasher=self._trasher,
                                               log=self._log, expect_created=expect_created)
                where = "to the Trash"
                if done + 1 < total:
                    last = self._progress(done + 1, total, last, tier=tier)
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
        # Compare what would be handed over: the slice with the last batch stamped on it. Keyed raw,
        # every slice after a batch differed from the stamped one handed before it, and each was
        # published (the re-read of 5 Dec 2026).
        snapshot = self._stamped(snapshot)
        key = display_key(snapshot)
        if key != self._handed_key:
            same_offer = self._handed_key is not None and _offer_key(snapshot) == _offer_key(self._handed)
            held = same_offer and (
                (bool(getattr(snapshot, "partial", False)) and now - self._handed_at < PARTIAL_HANDOFF_SECONDS)
                or (key is not None and key[0] == self._handed_key[0]
                    and now - self._handed_at < SIZE_HANDOFF_SECONDS)
            )
            if not held:
                self._hand(snapshot, now, publish=True)
        elif now - self._handed_at >= QUIET_HANDOFF_SECONDS:
            self._hand(snapshot, now, publish=False)

    def _stamped(self, snapshot: Any) -> Any:
        """*snapshot* with the last batch's folders and group, once a batch has run (SPEC 15.4)."""
        if snapshot is None or not self._last_batch[1]:
            return snapshot
        if (getattr(snapshot, "last_batch", None), getattr(snapshot, "last_batch_tier", None)) == (
                self._last_batch[1], self._last_batch[0]):
            return snapshot
        try:
            return replace(snapshot, last_batch=self._last_batch[1], last_batch_tier=self._last_batch[0])
        except Exception:  # noqa: BLE001 - a snapshot of another shape carries no batch
            return snapshot

    def _hand(self, snapshot: Any, now: float, *, publish: bool, told: tuple[str, ...] | None = None,
              carry: tuple[Any, ...] | None = None) -> None:
        snapshot = self._stamped(snapshot)  # every snapshot after a batch says which folders it held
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
