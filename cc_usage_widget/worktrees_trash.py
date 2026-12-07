"""Worktrees: moving one folder to the Trash, and putting it back. The only code here that moves one.

The design record is ``SPEC-CAPACITY.md`` section 14.5; the verdict belongs to the engine,
:meth:`cc_usage_widget.worktrees.WorktreeEngine.judge`. This module copies the shape of
:mod:`cc_usage_widget.capacity_stop`:

* Nothing here keeps a verdict. :func:`trash` calls *judge* at the moment it acts, after the
  person has answered, and refuses anything not offered with the verdict's own code.
* One folder per call. No ``git worktree prune``, no ``remove``, no branch touched, nothing
  deleted: git's registration is left alone, so a folder put back works again at once
  (measured 4 Dec 2026, ``trash-roundtrip-noprune.txt``). A prune would drop every worktree
  of the repository whose folder is missing, and with a detached one its last anchor.
* The trasher and the mover are parameters, and the real ones are not public names. With
  none given and ``CC_USAGE_WIDGET_NO_REVEAL`` set in the process's own environment nothing
  moves and the result says so. Every test file sets that variable.
* No path appears in a result, a sentence or a log line: the repository's folder name, the
  worktree's folder name, the outcome and a code. An exception's text can carry a path, so
  none is ever copied into a result.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from dataclasses import dataclass
from typing import Any, Callable

from .worktrees import WORKTREE_TIERS, WorktreeVerdict, _put_back_refusal

NO_REVEAL_ENV = "CC_USAGE_WIDGET_NO_REVEAL"

OUTCOME_MOVED = "moved"
"""The folder moved (to the Trash, or back from it)."""
OUTCOME_REFUSED = "refused"
"""Nothing moved; ``refusal`` says why."""
OUTCOME_SUPPRESSED = "suppressed"
"""Everything was allowed, and no trasher or mover was given in a test run, so nothing moved."""
OUTCOME_FAILED = "failed"
"""The system refused the move, or the panel could not check again."""

PUT_BACK_REFUSALS = ("not_in_trash", "trash_item_gone", "registration_gone", "place_taken")
"""Why Put back did nothing: the panel did not move it (or forgot, after a restart); the Trash
no longer holds it; git's registration was pruned, so the folder would not be a worktree
again; something now stands at its old place."""

Trasher = Callable[[str], str]
"""``trasher(path)``: move one folder to the Trash of its volume; returns where it landed.
Raises on failure."""

Mover = Callable[[str, str], None]
"""``mover(source, destination)``: move a folder back; raises on failure, and must refuse an
existing destination."""

Log = Callable[[str], None]


@dataclass(frozen=True)
class TrashResult:
    """What one action did. Safe to log and to print: it carries no path."""

    outcome: str
    token: str
    repo: str = ""
    name: str = ""
    refusal: str = ""
    """A :data:`cc_usage_widget.worktrees.TRASH_REFUSALS` code for :func:`trash`, a
    :data:`PUT_BACK_REFUSALS` code for :func:`put_back`."""
    message: str = ""
    """One sentence for a person."""
    tier: str = ""
    """The tier of the fresh verdict the move was decided on (SPEC 15.4), ``""`` when it had
    none or no verdict was taken."""

    @property
    def ok(self) -> bool:
        return self.outcome == OUTCOME_MOVED


_REFUSAL_SENTENCES = {
    "gone": "Its folder or git's record of it is gone.",
    "changed": ("Git now records it at another place, or another folder made since in its place, "
                "so nothing was moved."),
    "not_a_worktree": "It is not a worktree the panel can vouch for (a link, the main checkout, or its .git points elsewhere).",
    "maker": "Only worktrees Claude Code made can go to the Trash from here.",
    "locked": "It is locked.",
    "leased": "The app keeps it for a session.",
    "status_unreadable": "It could not be read in full (git did not answer, or the folder is too large to check), so it is kept.",
    "changes": "It has uncommitted or untracked changes.",
    "not_merged": "It holds commits that main does not have (as of the last fetch).",
    "ignored_files": "It holds ignored files that are not caches: they could be secrets or work.",
    "nested": "Something else lives inside it (another worktree, a repository or a mounted disk).",
    "in_use": "A process works inside it.",
    "live_session": ("It was made in a live session of this repository, or of a folder that holds the "
                     "repository or this folder, less than 24 hours ago, and that session may still need it."),
    "recent": "Something in it changed in the last 2 hours.",
    "other_volume": "It is on another disk than the Trash.",
    "panel_blind": "The panel cannot see which folders processes work in, so nothing is offered.",
    "not_in_trash": "The panel did not move it to the Trash, or no longer remembers where it went.",
    "trash_item_gone": "The Trash no longer holds it.",
    "registration_gone": "Git no longer lists it, so it would not work as a worktree again.",
    "place_taken": "Something now stands at its old place.",
    "tier_changed": "It changed since you were asked: it no longer is what you agreed to move.",
}


def refusal_sentence(code: str) -> str:
    """One sentence a person can read for a refusal code; a plain fallback for an unknown one."""
    return _REFUSAL_SENTENCES.get(code, "It may not be moved from here.")


_MSG_MOVED = "Moved to the Trash."
_MSG_PUT_BACK = "Put back."
_MSG_SUPPRESSED = "Nothing was moved: this is a test run."
_MSG_NOT_CHECKED = "The panel could not check it again, so nothing was moved."
_MSG_MOVE_FAILED = "The system refused the move; nothing was changed."
"""Fixed sentences: an exception's own message can carry a path, so none is ever copied."""


def log_line(result: TrashResult) -> str:
    """One line per folder (SPEC 14.5, 15.4): repository name, folder name, the tier when the
    verdict had one, outcome, and the code."""
    parts = ["worktrees", result.repo or "?", result.name or "?"]
    if result.tier:
        parts.append(result.tier)
    parts.append(result.outcome)
    if result.refusal:
        parts.append(result.refusal)
    return " · ".join(parts)


def _emit(log: Log | None, result: TrashResult) -> TrashResult:
    if log is not None:
        try:
            log(log_line(result))
        except Exception:  # noqa: BLE001 - a broken log must not undo a result
            pass
    return result


def _ns_trash(path: str) -> str:
    """The real trasher: ``NSFileManager trashItemAtURL``, the Trash of the folder's own volume,
    with Finder's collision naming. Imported lazily so the engine imports bare."""
    from Foundation import NSURL, NSFileManager  # type: ignore[import-not-found]

    url = NSURL.fileURLWithPath_(path)
    ok, landed, _error = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(url, None, None)
    if not ok or landed is None:
        raise OSError("the Trash refused the move")
    return str(landed.path())


_RENAME_EXCL = 0x00000004


def _rename_exclusive(source: str, destination: str) -> None:
    """The real mover: ``renamex_np(RENAME_EXCL)``, one atomic rename that fails when the
    destination exists. A plain rename would replace an empty folder standing there."""
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
    func = libc.renamex_np
    func.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    func.restype = ctypes.c_int
    if func(os.fsencode(source), os.fsencode(destination), _RENAME_EXCL) != 0:
        raise OSError(ctypes.get_errno(), "rename refused")


def _trasher_or_none(trasher: Trasher | None) -> Trasher | None:
    """The trasher to use, or ``None`` when nothing may move: none was given and this process
    runs with :data:`NO_REVEAL_ENV` set. Read from the real environment, with no parameter to
    override it."""
    if trasher is not None:
        return trasher
    if os.environ.get(NO_REVEAL_ENV):
        return None
    return _ns_trash


def _mover_or_none(mover: Mover | None) -> Mover | None:
    if mover is not None:
        return mover
    if os.environ.get(NO_REVEAL_ENV):
        return None
    return _rename_exclusive


def allowed_tiers(allow: Any) -> tuple[str, ...] | None:
    """*allow* as a tuple of tier names in the order of ``WORKTREE_TIERS``, each once, or
    ``None`` when it is not a tuple or list of tier names (an empty one included): an ask that
    cannot be understood moves nothing. Public: the move and the job's reading of an ask
    (``worktrees_job.trash_ask``) share this one reading of a tier list."""
    if not isinstance(allow, (tuple, list)) or not allow:
        return None
    if not all(isinstance(tier, str) and tier in WORKTREE_TIERS for tier in allow):
        return None
    return tuple(tier for tier in WORKTREE_TIERS if tier in allow)


class _NoStamp:
    """The type of :data:`NO_STAMP`."""

    _one: "_NoStamp | None" = None

    def __new__(cls) -> "_NoStamp":
        if cls._one is None:
            cls._one = super().__new__(cls)
        return cls._one

    def __repr__(self) -> str:
        return "NO_STAMP"


NO_STAMP: Any = _NoStamp()
"""*expect_created* of a move that carries no stamp: a group's move, whose folders travel with
their own rule (SPEC 15.4). ``None`` is a stamp too, one whose time could not be read, and it
refuses the move."""


def stamp_ok(value: Any) -> bool:
    """Whether *value* is what *expect_created* may hold: :data:`NO_STAMP`, ``None`` (a time not
    read, which refuses), or a positive finite number of epoch seconds. Public: the job reads an
    ask's stamp with this one function (``worktrees_job.trash_ask``)."""
    if value is NO_STAMP or value is None:
        return True
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value > 0 and value == value and value != float("inf"))


def _stamp_holds(engine: Any, token: str, expect: Any) -> bool:
    """Whether the folder now registered under *token* is the one whose row was drawn: made at
    the time the row said. ``False`` when either time cannot be read: unknown is never "the
    same folder"."""
    if expect is NO_STAMP:
        return True
    if not stamp_ok(expect) or expect is None:
        return False
    try:
        now = engine.created_of(token)
    except Exception:  # noqa: BLE001 - an engine that cannot say has not vouched for the folder
        return False
    if not stamp_ok(now) or now is None:
        return False
    return float(now) == float(expect)


def trash(token: str, *, engine: Any, allow: tuple[str, ...] | None = None, trasher: Trasher | None = None,
          log: Log | None = None, expect_created: Any = NO_STAMP) -> TrashResult:
    """Move ONE worktree folder to the Trash, on a verdict taken now.

    With no *allow* the rule is the one of SPEC 14.5, unchanged: anything not offered (all ten
    rules) is refused with the verdict's code and its sentence. With *allow*, a tuple of tier
    names (SPEC 15.4), the folder moves when the fresh verdict's tier is one of them; a folder
    with no tier is refused with the verdict's own code (why it is kept), and one now in another
    tier than the person agreed to with ``tier_changed``. An offered verdict counts as
    ``safe``, which it always is. Nothing else happens: no prune, no branch, no delete. The
    engine remembers where the folder landed, in memory, for :func:`put_back`. Never raises.

    *expect_created* is the stamp a single folder's Move carries (:attr:`Worktree.created` of
    the row that was drawn). The token is a hash of git's admin folder, which git reuses for
    the next worktree of the same name: a folder made in its place since would pass every
    fresh rule as itself. So with a stamp, the move is refused ``changed`` when the folder now
    registered under the token was made at another time, or when either time cannot be read.
    That check is the last one before the trasher. :data:`NO_STAMP` (a group's move) skips it."""
    token = str(token or "")
    try:
        repo, name = engine.names_of(token)
    except Exception:  # noqa: BLE001 - see the docstring
        repo, name = "", ""
    tiers = None if allow is None else allowed_tiers(allow)
    if allow is not None and tiers is None:
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_NOT_CHECKED))
    try:
        verdict = engine.judge(token)
    except Exception:  # noqa: BLE001 - see the docstring
        verdict = None
    if not isinstance(verdict, WorktreeVerdict) or verdict.token != token:
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_NOT_CHECKED))
    repo, name = verdict.repo or repo, verdict.name or name
    tier = verdict.tier if verdict.tier in WORKTREE_TIERS else ""
    shown = tier
    if verdict.offered and not tier:
        tier = "safe"  # a verdict that offers is safe by construction (a stand-in may not say so)
    if tiers is None:
        go, code = verdict.offered, verdict.refusal or "status_unreadable"
    elif tier in tiers:
        go, code = True, ""
    elif not tier:
        go, code = False, verdict.refusal or "status_unreadable"
    else:
        go, code = False, "tier_changed"
    if not go:
        return _emit(log, TrashResult(OUTCOME_REFUSED, token, repo, name, refusal=code,
                                      message=refusal_sentence(code), tier=shown))
    if not _stamp_holds(engine, token, expect_created):
        return _emit(log, TrashResult(OUTCOME_REFUSED, token, repo, name, refusal="changed",
                                      message=refusal_sentence("changed"), tier=shown))
    use = _trasher_or_none(trasher)
    if use is None:
        return _emit(log, TrashResult(OUTCOME_SUPPRESSED, token, repo, name, message=_MSG_SUPPRESSED, tier=shown))
    try:
        path = engine.path_of(token)
    except Exception:  # noqa: BLE001 - see the docstring
        path = None
    if not path:
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_NOT_CHECKED, tier=shown))
    try:
        landed = use(path)
    except Exception:  # noqa: BLE001 - the text of the error could carry a path
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_MOVE_FAILED, tier=shown))
    if isinstance(landed, str) and landed:
        engine.note_trashed(token, landed)
    return _emit(log, TrashResult(OUTCOME_MOVED, token, repo, name, message=_MSG_MOVED, tier=shown))


def put_back(token: str, *, engine: Any, mover: Mover | None = None, log: Log | None = None) -> TrashResult:
    """Move a folder this panel put in the Trash back to its old place.

    Checks, now and through the engine (:meth:`WorktreeEngine.put_back_check`, which owns the
    reading of git's record): the panel remembers it, the item at the place it landed is the
    one that landed there, git's registration still names its old place (a pruned one would
    leave a folder that is no longer a worktree), and the place is free. The mover then
    refuses a destination that appeared since. Never raises."""
    token = str(token or "")
    try:
        repo, name = engine.names_of(token)
        place = engine.trashed_place(token)
    except Exception:  # noqa: BLE001 - see the docstring
        return _emit(log, TrashResult(OUTCOME_FAILED, token, message=_MSG_NOT_CHECKED))

    def refused(code: str) -> TrashResult:
        return _emit(log, TrashResult(OUTCOME_REFUSED, token, repo, name, refusal=code,
                                      message=refusal_sentence(code)))

    if place is None:
        return refused("not_in_trash")
    landed, old, admin = place
    try:
        check = getattr(engine, "put_back_check", None)
        if callable(check):
            code = check(token)
        else:
            # An engine without the check (a stand-in) gets the same reader with no identity,
            # which it cannot hold: never a second parser of git's record here.
            code = _put_back_refusal(landed, old, admin, None, os.lstat, check_ident=False)
    except Exception:  # noqa: BLE001 - see the docstring
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_NOT_CHECKED))
    if not isinstance(code, str) or (code and code not in PUT_BACK_REFUSALS):
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_NOT_CHECKED))
    if code:
        return refused(code)
    use = _mover_or_none(mover)
    if use is None:
        return _emit(log, TrashResult(OUTCOME_SUPPRESSED, token, repo, name, message=_MSG_SUPPRESSED))
    try:
        use(landed, old)
    except Exception:  # noqa: BLE001 - the text of the error could carry a path
        return _emit(log, TrashResult(OUTCOME_FAILED, token, repo, name, message=_MSG_MOVE_FAILED))
    engine.note_put_back(token)
    return _emit(log, TrashResult(OUTCOME_MOVED, token, repo, name, message=_MSG_PUT_BACK))
