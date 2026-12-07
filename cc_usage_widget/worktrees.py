"""Worktrees: which git worktrees on this Mac could lose work, and which few may go to the Trash.

The design record is ``SPEC-CAPACITY.md`` section 14 (it replaces 4.14). This module is the
engine: it finds worktrees from git's own files, reads each one's state in bounded slices, and
judges one folder at a time against the rule of section 14.4. The move itself lives in
:mod:`cc_usage_widget.worktrees_trash`, behind an injected seam.

What every caller may rely on:

* **Paths stay inside the engine.** :class:`Worktree`, :class:`WorktreeSnapshot`,
  :class:`WorktreeVerdict` and :class:`TrashedWorktree` hold a token (``wt:`` and a short hash
  of the admin folder's path), the repository's folder name and the worktree's own folder
  name. No path, no branch name and no lock text is in them (SPEC 14.2). :meth:`path_of` is
  for the worker that moves a folder, and nothing it returns may be shown or logged.
* **Enumeration reads files, not git.** ``<common>/worktrees/<id>/gitdir``, ``locked`` and
  ``HEAD`` (git-worktree(1), DETAILS). Git runs only for status and history, through ONE
  injectable runner, always with ``--no-optional-locks`` and ``core.fsmonitor=false`` (a read
  must not take an agent's ``index.lock`` or start a daemon inside the folder) and a time-out
  per call. A time-out or a non-zero exit is unknown, never clean.
* **The verdict is fresh.** :meth:`WorktreeEngine.judge` reads every rule of 14.4 again for
  that one folder at the moment it is called, over the whole folder: a move reaches the whole
  folder, so a check of one part of it protects nothing (the lesson of the Stop slice's
  review, where a guard read one process while the action reached a tree).
* **Nothing here changes anything.** No git command that writes, no prune, no move, no
  delete. The engine runs ``git status``, ``ls-files -v``, ``rev-list``,
  ``merge-base --is-ancestor``, ``symbolic-ref -q HEAD`` and ``for-each-ref`` only, with none of the caller's ``GIT_``
  variables (:func:`_git_env`).

Standard library only: this module imports with ``rumps`` and ``claude_swap`` masked.
"""

from __future__ import annotations

import bisect
import ctypes
import ctypes.util
import hashlib
import json
import os
import re
import stat as stat_mod
import struct
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Sequence

# ---------------------------------------------------------------------------
# Names the lanes share (SPEC 14.9). A rename here breaks the menu, the CLI and the worker.
# ---------------------------------------------------------------------------

WORKTREE_STATES = ("in_use", "leased", "locked", "recent", "changes", "only_here", "unmerged", "merged",
                   "gone", "unknown")
"""The states in the order they are tried: the first that holds is the state (SPEC 14.3)."""

WORKTREE_MAKERS = ("claude_code", "codex", "app", "unknown")
"""Who made a worktree, from where it lives and never guessed (SPEC 14.3)."""

TRASH_REFUSALS = ("gone", "changed", "not_a_worktree", "maker", "locked", "leased", "status_unreadable",
                  "changes", "not_merged", "ignored_files", "nested", "in_use", "live_session", "recent",
                  "other_volume", "panel_blind", "tier_changed")
"""Why a folder is not offered, or not moved. ``status_unreadable`` covers every read that could
not be made in full (status, ancestry, the ignored list, whether HEAD is on a branch, a walk of
the folder past its budget): a failed read means not offered (SPEC 14.4). ``live_session``: made
in a live session of its repository, or of a folder that holds the repository, less than
:data:`LEASE_SECONDS` ago (SPEC 17.6, 17.11).
``tier_changed`` is the move's own (SPEC 15.4): the folder is now in another tier than the
person agreed to."""

LEASE_SECONDS = 86400.0
"""SPEC 17.6: a worktree made after a live Claude Code session of its repository started is kept
for this long after it was made, while that session lives. After it the other rules decide alone."""

_SessionScan = tuple[dict[str, tuple[float | None, ...]], int, int, tuple[tuple[str, "float | None"], ...]]
"""SPEC 17.6's sessions as one walk of the process table reads them: the starts by repository
(folded common git folder), how many processes could not be read (a Claude Code process whose
folder is unreadable among them), how many Claude Code processes were seen at all (a scan
that saw none while the session registry lists one is wrong about what lives), and every
session's own folder (folded) with its start, in a repository or not: SPEC 17.11 asks of each
whether it holds the repository."""

_Session = tuple[str, "float | None"]
"""A live session as the session registry names it: its folder, and its start in epoch seconds
(``None`` when the registry had none)."""


def _sessions_of(items: Iterable[Any]) -> tuple[_Session, ...]:
    """The live sessions a caller hands over: a ``(folder, start)`` pair (the fleet row's
    ``cwd`` and ``started_at``), or a bare folder, which is a session of unknown start. A start
    that is not a positive finite number (the row's ``0.0`` when the record had none) is unknown
    too: unknown is never "after". Items with no folder are dropped."""
    out: list[_Session] = []
    for item in items:
        if isinstance(item, str):
            folder, start = item, None
        elif isinstance(item, (tuple, list)) and len(item) == 2 and isinstance(item[0], str):
            folder, start = item[0], item[1]
        else:
            continue
        if not folder:
            continue
        known = (isinstance(start, (int, float)) and not isinstance(start, bool)
                 and start > 0 and start == start and start != float("inf"))
        out.append((folder, float(start) if known else None))
    return tuple(out)

SESSION_SCAN_SECONDS = 5.0
"""How long one walk of the process table for SPEC 17.6's sessions is shared among the verdicts
of one slice, by the engine's monotonic clock; past it the next verdict walks the table again."""

EVIDENCE_LIVE_SESSION = "made in a live session of this repository"
"""SPEC 17.6's own words for the reason, kept as the contract's name for it. No surface prints this
constant: a row's quiet line comes from the theme (``made in a live session``) and the sentence at
the move from ``worktrees_trash``, which names a folder that holds the repository or the worktree
too (SPEC 17.11)."""

WORKTREE_TIERS = ("safe", "yours", "local", "work")
"""Which action may move a folder (SPEC 15.2); ``""`` means kept. Read from one fresh verdict,
the first line of 15.2's table that holds: see :func:`_tier_of`."""

JUDGED_STATES = ("merged", "unmerged", "changes", "only_here")
"""The states whose rows need a verdict to have a tier (SPEC 15.2). Every other state keeps its
folder by itself (in use, leased, locked, recent, gone, unknown), so its tier is ``""`` with no
judge. The clean ones are judged first: they are the ones that can go as a group."""

LOCAL_NAMES_SHOWN = 3
LOCAL_NAME_CHARS = 32
"""At most three names of ignored entries that are not regenerable, the last path part only, cut
at 32 characters each (SPEC 15.2). They reach one folder's sheet and ``why`` and nothing else."""

RECENT_SECONDS = 7200.0
"""Rule 9 and the ``recent`` state: anything changed in the last 120 minutes (``wt-gc.sh``)."""

TRASH_RULES = ("registered", "maker", "unlocked", "status_clean", "merged", "ignored_caches", "not_nested",
               "no_process", "untouched", "same_volume")
"""The ten rules of SPEC 14.4 in order: the codes of :attr:`WorktreeVerdict.checks`."""

CACHE_NAMES = ("node_modules", ".next", ".turbo", "coverage", "playwright-report", "test-results",
               ".pnpm-store", ".DS_Store", "next-env.d.ts", "__pycache__")
"""Rule 6's regenerable caches, by an ignored entry's own name (``wt-gc.sh`` lines 55 and 78)."""
CACHE_SUFFIXES = (".tsbuildinfo",)

REGENERABLE_NAMES = ("dist", "build", ".vercel", ".astro", ".nuxt", ".output", ".svelte-kit", ".cache",
                     ".parcel-cache", ".vite", ".swc", ".eslintcache", ".pytest_cache", ".mypy_cache",
                     ".ruff_cache", ".tox", ".gradle", ".dart_tool", "Pods", ".wrangler", ".expo",
                     "storybook-static", ".nyc_output", ".ipynb_checkpoints", ".venv", "venv", "target", ".temp")
"""Rule 6 widened (SPEC 15.3): build outputs and tool caches, by an ignored entry's own name, on
top of :data:`CACHE_NAMES`. Left out on purpose, because they can be work or secrets: ``out``,
``tmp``, ``logs``, ``*.log``, ``.local``, ``.data``, ``shots``, ``media``, every ``.env*``,
``.secrets``. Measured on this Mac (``worktree-ignored-names.txt``): ``dist``, ``.vercel`` and
``.astro`` alone kept 94, 81 and 76 clean worktrees from any offer."""
REGENERABLE_SUFFIXES = (".egg-info",)
HUSKY_GENERATED = (".husky", "_")

ASIDE_PREFIX = ".ccd-trash"
"""Folders an earlier tool moved aside (SPEC 18.2): ``.ccd-trash`` or ``.ccd-trash-<suffix>``,
the shape :mod:`cc_usage_widget.capacity` already reads in a process's folder."""
"""Every entry under ``.husky/_/`` is husky's generated hook files (SPEC 15.3)."""

GIT_TIMEOUT_SECONDS = 10.0
"""Each git call (SPEC 14.6)."""
SLICE_SECONDS = 2.0
"""The default budget of one :meth:`WorktreeEngine.read_slice` (SPEC 14.6)."""
ROOT_WALK_DEPTH = 4
ROOT_WALK_SECONDS = 3600.0
"""The optional root is walked four levels deep, at most once an hour (SPEC 14.2)."""
WALK_ENTRY_BUDGET = 200_000
"""The judge's walk of one folder. Past it the walk is incomplete, and an incomplete walk is a
failed read: the folder is not offered."""
SIZE_FILES_PER_PASS = 20_000
"""Entries one call of :meth:`WorktreeEngine.walk_sizes` lstats at most, folders and links
counted with files (SPEC 14.7: capped per pass); the call also stops at its time budget, which
is what binds on this Mac (about 4,000 entries a second, ``worktree-tiers.txt``)."""
SIZE_STEP_SECONDS = 2.0
SIZE_PERIOD_SECONDS = 10.0
"""At most 2 s of size walking in any 10 s (SPEC 15.5), paced by the job."""
SIZE_RECHECK_SECONDS = 86400.0
"""A size is walked again after 24 hours whatever its key (SPEC 15.5)."""
OFFER_RECHECK_SECONDS = 600.0
"""How long a slice trusts an offer before judging again; the move always judges again."""
VERDICT_RECHECK_SECONDS = 21600.0
"""How long a slice trusts a verdict that offers nothing before judging again: six hours. Every row
in :data:`JUDGED_STATES` has one now, and each judge walks its whole folder: the first full read on
this Mac judged 69 rows in 388 s and 214 s of CPU (5 December 2026), so an hourly round would cost
that every hour. A verdict only sorts a row into its group on screen; the move always judges again,
and a row whose key or state moves loses its verdict at once."""
STATE_RECHECK_SECONDS = 3600.0
"""A state reading older than this is read again whatever its key, the oldest first and inside
the slice budget. The key cannot see an edit to a tracked file in a subfolder (no index write
under ``--no-optional-locks``, no change to the top folder's time), so without it a row read
clean would say ``merged`` for ever over uncommitted work."""

GIT_FLAGS = ("--no-optional-locks", "-c", "core.fsmonitor=false")
"""Put before every git command the engine runs."""

EVIDENCE_SESSION = "a session works here"
EVIDENCE_PROCESS = "a process works here"
EVIDENCE_LEASED = "the app keeps it for a session"
EVIDENCE_LOCKED = "locked"
EVIDENCE_MERGED = "clean, merged into main (as of the last fetch)"
EVIDENCE_GONE = "git still lists it; the folder is gone"
EVIDENCE_UNKNOWN = "could not be read"
EVIDENCE_NOT_READ = "not read yet"

Runner = Callable[[Sequence[str], str, float], "tuple[int, str] | None"]
"""``runner(args, cwd, timeout)``: run ``git`` with *args* in *cwd*. ``(exit code, stdout)``, or
``None`` when it timed out or could not start. The engine passes :data:`GIT_FLAGS` first."""

Lstat = Callable[[str], os.stat_result]

_EXCLUDED_FROM_RECENT = ("node_modules", ".next", ".turbo", ".git")
"""The state reader's recency walk skips these, as ``wt-gc.sh`` does: it is a display figure.
The judge's walk skips nothing."""


def evidence_recent(age_seconds: float) -> str:
    return f"changed {max(0, int(age_seconds // 60))} min ago"


def evidence_changes(count: int) -> str:
    return f"{int(count)} uncommitted or untracked"


def evidence_only_here(count: int) -> str:
    noun = "commit" if int(count) == 1 else "commits"
    return f"{int(count)} {noun} on no branch: only this folder holds them"


def evidence_unmerged(count: int) -> str:
    noun = "commit" if int(count) == 1 else "commits"
    return f"{int(count)} {noun} not in main"


# ---------------------------------------------------------------------------
# What is published. No field holds a path, a branch name or lock text.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Worktree:
    token: str
    repo: str
    """The repository's folder name."""
    name: str
    """The worktree's own folder name."""
    maker: str
    state: str
    evidence: str
    changes: int | None = None
    ahead: int | None = None
    """Commits HEAD has that the default branch (as last fetched) lacks."""
    age_seconds: float | None = None
    """Since the newest change the state reader saw, or ``None`` when it could not tell."""
    size_min: int | None = None
    """At least this many bytes would be released once the Trash is emptied; filled for every
    row the size walk has reached (SPEC 15.5), ``None`` for one it has not (never a zero)."""
    size_partial: bool = False
    """The figure is from a walk under way, or from before the row's key moved."""
    offered: bool = False
    refusal: str = ""
    tier: str = ""
    """One of :data:`WORKTREE_TIERS`, or ``""``: kept, or not judged yet (SPEC 15.2)."""
    on_branch: bool | None = None
    """HEAD is on a branch, or a branch or remote ref holds it; ``None`` when not read."""
    local_count: int = 0
    """Ignored entries that are not regenerable (SPEC 15.3)."""
    local_names: tuple[str, ...] = ()
    """At most three of them, last path part only. For one folder's sheet and ``why`` only:
    never a log line, a notification or JSON."""
    created: float | None = None
    """When ``git worktree add`` made it: the birth time of its own admin folder, in epoch
    seconds, or ``None`` when that could not be read. The stamp a single folder's Move carries
    (``worktrees_trash.trash``'s ``expect_created``): the token is a hash of the admin folder's
    path, and git reuses that path for the next worktree of the same name, so the token alone
    cannot tell the folder that was drawn from one made in its place since."""


@dataclass(frozen=True)
class TrashedWorktree:
    token: str
    repo: str
    name: str
    moved_at: float


@dataclass(frozen=True)
class Aside:
    """Folders an earlier tool moved aside into ``.ccd-trash`` folders beside the repositories
    (SPEC 18.2): how many, at least how many bytes they hold, and whether that figure is still
    being walked. Never a name or a path: nothing offers to delete them, and none is drawn."""

    count: int
    size_min: int | None
    """At least this many bytes, by the walk rules of 15.5; ``None`` while no walk has read a
    figure (not reached yet, held, or the volume cannot say): unknown, never zero."""
    partial: bool
    """A walk is under way, has not started or is due again: the figure is a lower bound still
    moving."""


@dataclass(frozen=True)
class WorktreeSnapshot:
    read_at: float
    ok: bool = True
    repos: int = 0
    sources: tuple[str, ...] = ()
    items: tuple[Worktree, ...] = ()
    trashed: tuple[TrashedWorktree, ...] = ()
    partial: bool = False
    notes: tuple[str, ...] = ()
    repos_holding: int = 0
    """How many of the ``repos`` searched hold at least one listed worktree. Most repositories a
    source leads to hold none (:func:`repos_phrase`)."""
    sizes_left: int = 0
    """Rows whose size is not walked yet, or is due again (SPEC 15.5)."""
    moving: tuple[int, int] | None = None
    """``(done, total)`` while a batch moves to the Trash (SPEC 15.4); set by the job."""
    moving_tier: str = ""
    """The group of the batch now moving (``safe`` for an ask that keeps 14.5's rule, whose
    folders are all offered and so all safe); empty when no batch moves or its ask named several.
    In the data, not the view, so every surface draws the progress under the same group."""
    last_batch: tuple[str, ...] = ()
    """The tokens of the last batch the job ran, whatever each folder's outcome: a surface counts
    what moved by matching them against :attr:`trashed`."""
    last_batch_tier: str = ""
    """The group of :attr:`last_batch`, under the same rule as :attr:`moving_tier`."""
    aside: Aside | None = None
    """What earlier tools moved aside into ``.ccd-trash`` folders (SPEC 18.2), or ``None`` when no
    such folder was found or the read did not get there."""
    counts_why: tuple[tuple[str, int], ...] = ()
    """Why the rows that may not go are kept (SPEC 18.2): ``(code, count)`` pairs, the commonest
    first, ties by code. A code is one of :data:`TRASH_REFUSALS`. Offered rows and rows not
    judged yet are not counted. From the verdicts in hand: no extra read."""


def repos_phrase(snapshot: Any) -> str:
    """``23 of 85 repositories``: how many of the repositories searched hold a listed worktree.
    The plain count would read as if the worktrees were spread over all of them. ``3
    repositories`` when every one holds some, or when that count is not known."""
    repos = int(getattr(snapshot, "repos", 0) or 0)
    holding = int(getattr(snapshot, "repos_holding", 0) or 0)
    noun = "repository" if repos == 1 else "repositories"
    return f"{holding} of {repos} {noun}" if 0 < holding < repos else f"{repos} {noun}"


@dataclass(frozen=True)
class WorktreeVerdict:
    """One fresh reading of the ten rules for one folder. ``checks`` holds every rule of
    :data:`TRASH_RULES` in order with ``True`` (holds), ``False`` (fails) or ``None`` (could not
    be read, which also means not offered)."""

    token: str
    repo: str = ""
    name: str = ""
    offered: bool = False
    refusal: str = ""
    """``""`` when offered. With a tier, the first rule of the ten that did not hold; with no
    tier, the reason it is kept (the first line of 15.2's table that keeps it)."""
    checks: tuple[tuple[str, bool | None], ...] = ()
    tier: str = ""
    on_branch: bool | None = None
    local_count: int = 0
    local_names: tuple[str, ...] = ()

    def check(self, rule: str) -> bool | None:
        for code, outcome in self.checks:
            if code == rule:
                return outcome
        return None


# ---------------------------------------------------------------------------
# Git's files
# ---------------------------------------------------------------------------


def _read_text(path: str, limit: int = 4096) -> str | None:
    try:
        with open(path, "rb") as handle:
            return handle.read(limit).decode("utf-8", "surrogateescape")
    except OSError:
        return None


def _gitdir_of_dotgit_file(folder: str) -> str | None:
    """The admin folder a ``.git`` FILE in *folder* names (``gitdir: <path>``), resolved
    against *folder* when relative; ``None`` for a ``.git`` that is not a regular file."""
    dotgit = os.path.join(folder, ".git")
    try:
        st = os.lstat(dotgit)
    except OSError:
        return None
    if not stat_mod.S_ISREG(st.st_mode):
        return None
    text = _read_text(dotgit)
    if not text or not text.startswith("gitdir:"):
        return None
    target = text[len("gitdir:"):].strip()
    if not target:
        return None
    return os.path.normpath(os.path.join(folder, target))


def _common_of_admin(admin: str) -> str | None:
    """``<admin>/commondir`` leads to the repository's common folder."""
    text = _read_text(os.path.join(admin, "commondir"))
    if text is None:
        return admin if os.path.isdir(os.path.join(admin, "worktrees")) else None
    target = text.strip()
    return os.path.normpath(os.path.join(admin, target)) if target else None


def _common_for(dotgit_parent: str) -> str | None:
    """The common git folder for a folder holding ``.git`` (a folder or a file)."""
    dotgit = os.path.join(dotgit_parent, ".git")
    try:
        st = os.lstat(dotgit)
    except OSError:
        return None
    if stat_mod.S_ISDIR(st.st_mode):
        nested = _common_of_admin(dotgit) if os.path.exists(os.path.join(dotgit, "commondir")) else None
        return nested or dotgit
    admin = _gitdir_of_dotgit_file(dotgit_parent)
    return _common_of_admin(admin) if admin else None


def _worktree_path_of_admin(admin: str) -> str | None:
    """``<admin>/gitdir`` names ``<worktree>/.git``; relative to *admin* when relative."""
    text = _read_text(os.path.join(admin, "gitdir"))
    if not text:
        return None
    target = os.path.normpath(os.path.join(admin, text.strip()))
    if os.path.basename(target) != ".git":
        return None
    return os.path.dirname(target)


def _head_of(admin: str) -> tuple[str, bool] | None:
    """``(HEAD text, detached)``; the text is kept only inside the engine (a cache key)."""
    text = _read_text(os.path.join(admin, "HEAD"))
    if text is None:
        return None
    text = text.strip()
    return text, not text.startswith("ref:")


def _real(path: str) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return os.path.abspath(path)


def _fold(path: str) -> str:
    """For comparing paths: real, and case-folded because APFS is case-insensitive by
    default. Folding makes more paths look alike, so it is used where a match refuses (the
    main checkout, a leased folder, a process or another worktree inside), as the key of the
    lookups those tests read, for the walk up from a folder the desktop app lists, and for the
    labels ``codex`` and ``app`` of who made a folder, which grant nothing; never where a match
    grants. There, as the maker test does for rule 2, paths are compared without folding: on a
    case-sensitive volume ``.Claude/Worktrees`` is another folder than Claude Code's.

    APFS also takes the composed and the decomposed spelling of a name for one folder (``é`` as
    one character or as ``e`` and an accent), and ``realpath`` keeps whichever was typed: both
    are folded to one spelling here, for the same reason (SPEC 17.11)."""
    real = _real(path).rstrip("/")
    if real.isascii():
        return real.casefold() or "/"
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", real).casefold()) or "/"


def _same_place(a: str, b: str) -> bool:
    """Real paths equal as spelled, with no case folding: for a test where a match grants."""
    return (_real(a).rstrip("/") or "/") == (_real(b).rstrip("/") or "/")


def _inside(child: str, parent: str) -> bool:
    """At or under, on a path boundary: ``/x/wt1`` is not inside ``/x/wt10``. Both folded."""
    return child == parent or child.startswith(parent.rstrip("/") + "/")


TOKEN_RE = re.compile(r"wt:[0-9a-f]{10}")
"""The shape :func:`token_for` gives: ``wt:`` and ten hex characters. The one copy: the size file
reader here, the worker's payload check (``app``) and the command line all check tokens with it,
so a change to :func:`token_for` cannot leave a second pattern refusing every new token."""


def token_for(admin: str) -> str:
    return "wt:" + hashlib.sha256(_real(admin).encode("utf-8", "surrogateescape")).hexdigest()[:10]


def _repo_name(common: str) -> str:
    base = os.path.basename(common.rstrip("/"))
    if base == ".git":
        return os.path.basename(os.path.dirname(common.rstrip("/"))) or "?"
    return (base[:-4] if base.endswith(".git") else base) or "?"


def _main_checkout(common: str) -> str | None:
    return os.path.dirname(common.rstrip("/")) if os.path.basename(common.rstrip("/")) == ".git" else None


def _is_cache(entry: str) -> bool:
    """Whether an ignored entry (a path relative to the worktree, as ``git status`` prints it) is
    regenerable (SPEC 14.4 rule 6, widened by 15.3): by its own name, by a suffix, or anywhere
    under ``.husky/_/``."""
    parts = [part for part in entry.rstrip("/").split("/") if part]
    if not parts:
        return False
    base = parts[-1]
    if base in CACHE_NAMES or base in REGENERABLE_NAMES:
        return True
    if base.endswith(CACHE_SUFFIXES) or base.endswith(REGENERABLE_SUFFIXES):
        return True
    return any(tuple(parts[i:i + 2]) == HUSKY_GENERATED for i in range(len(parts) - 1))


def _local_names(entries: Sequence[str]) -> tuple[str, ...]:
    """At most :data:`LOCAL_NAMES_SHOWN` distinct last path parts, each cut at
    :data:`LOCAL_NAME_CHARS` characters: enough for a person to know what the folder holds,
    never a path."""
    names: list[str] = []
    for entry in entries:
        parts = [part for part in entry.rstrip("/").split("/") if part]
        name = (parts[-1] if parts else "?")[:LOCAL_NAME_CHARS]
        if name not in names:
            names.append(name)
        if len(names) >= LOCAL_NAMES_SHOWN:
            break
    return tuple(names)


_KEPT_RULES = ("registered", "unlocked", "not_nested", "no_process", "untouched", "same_volume")
"""Line a of SPEC 15.2's table: a rule here that fails or could not be read keeps the folder."""


def _tier_of(checks: Mapping[str, bool | None], *, on_branch: bool | None, ignored_read: bool,
             local_count: int, locked: bool) -> tuple[str, str]:
    """``(tier, kept)``: the first line of SPEC 15.2's table that holds. *kept* is the refusal
    code of the line that keeps the folder when the tier is ``""``, else ``""``.

    a. rule 1, 3, 7, 8, 9 or 10 fails or could not be read: kept;
    b. rule 4 could not be read (status failed, or a tracked file hides its edits): kept;
    c. rule 4 fails (uncommitted or untracked files): ``work``;
    d. whether HEAD is on a branch, or the ignored list, could not be read: kept;
    e. HEAD on no branch and no branch or remote ref holds it: ``work``;
    f. some ignored entry is not regenerable: ``local``;
    g. made by Claude Code: ``safe``; h. anything else: ``yours``."""
    for rule in _KEPT_RULES:
        outcome = checks.get(rule)
        if outcome is not True:
            return "", _refusal_for(rule, outcome, locked=locked)
    status = checks.get("status_clean")
    if status is None:
        return "", "status_unreadable"
    if status is False:
        return "work", ""
    if on_branch is None or not ignored_read:
        return "", "status_unreadable"
    if on_branch is False:
        return "work", ""
    if local_count:
        return "local", ""
    return ("safe" if checks.get("maker") is True else "yours"), ""


# ---------------------------------------------------------------------------
# Running git
# ---------------------------------------------------------------------------


def _git_env() -> dict[str, str]:
    """The caller's environment without one ``GIT_`` name, then the two this module sets.

    ``GIT_DIR``, ``GIT_WORK_TREE``, ``GIT_INDEX_FILE``, ``GIT_COMMON_DIR``, ``GIT_CONFIG_*`` and
    the rest tell git which repository, index or config to read, and they beat the folder the
    call runs in. A ``bswap worktrees trash`` started from a git hook or ``rebase --exec``
    inherits them, and the judge would then read another tree than the folder it is about to
    move: it could read clean while the folder holds changes. Every call here names its
    repository by its working folder (or ``--git-dir``) and nothing else."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def default_runner(args: Sequence[str], cwd: str, timeout: float) -> tuple[int, str] | None:
    """The real runner: ``git`` with *args*, no stdin, killed at *timeout*."""
    try:
        done = subprocess.run(
            ["git", *args], cwd=cwd, env=_git_env(), stdin=subprocess.DEVNULL,
            capture_output=True, timeout=max(0.05, float(timeout)),
        )
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    return done.returncode, done.stdout.decode("utf-8", "surrogateescape")


# ---------------------------------------------------------------------------
# The desktop app's registry of worktrees (SPEC 14.2): the one source of leases
# ---------------------------------------------------------------------------

APP_REGISTRY_PATH = "~/Library/Application Support/Claude/git-worktrees.json"
"""Where the Claude desktop app keeps the worktrees it made and the ones a session holds."""
_APP_REGISTRY_MAX_BYTES = 8 * 1024 * 1024

AppRegistry = Callable[[], "tuple[tuple[str, ...], tuple[str, ...]] | None"]
"""``() -> (listed, leased)`` folder paths, or ``None`` when the registry could not be read."""


def read_app_registry(path: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """``(listed, leased)``: the folders the desktop app's registry lists, and those of them an
    entry's ``leasedBy`` keeps for a session. Every leased folder is also listed.

    ``((), ())`` when the file does not exist: no registry is a reading, and it says no folder
    is kept. ``None`` when it exists and cannot be read or understood, because a lease that
    could not be read is unknown, and unknown is never "not leased". The shape seen on a Mac on
    4 December 2026 is an object whose ``worktrees`` key holds an object (empty there); a tool
    written for that app reads, per entry, a string ``path`` and an optional string
    ``leasedBy``. So ``worktrees`` is an object (its values are the entries) or a list; each
    entry is an object with a non-empty string ``path``; ``leasedBy`` is absent, ``null`` or a
    string. Anything else is not understood."""
    target = os.path.expanduser(APP_REGISTRY_PATH if path is None else path)
    try:
        with open(target, "rb") as handle:
            raw = handle.read(_APP_REGISTRY_MAX_BYTES + 1)
    except FileNotFoundError:
        return (), ()
    except OSError:
        return None
    if len(raw) > _APP_REGISTRY_MAX_BYTES:
        return None  # read in part is not read
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    found = data.get("worktrees")
    if isinstance(found, dict):
        items: list[Any] = list(found.values())
    elif isinstance(found, list):
        items = found
    else:
        return None
    listed: list[str] = []
    leased: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        folder = item.get("path")
        if not isinstance(folder, str) or not folder.strip():
            return None
        holder = item.get("leasedBy")
        if holder is not None and not isinstance(holder, str):
            return None
        listed.append(folder)
        if holder and holder.strip():
            leased.append(folder)
    return tuple(listed), tuple(leased)


def _no_app_registry() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The reader under the test switch: no registry, so no test reads the person's file."""
    return (), ()


# ---------------------------------------------------------------------------
# Sizes: the private size of a file, which reads 0 for a clone (SPEC 14.7)
# ---------------------------------------------------------------------------

_ATTR_BIT_MAP_COUNT = 5
_ATTR_CMN_RETURNED_ATTRS = 0x80000000
_ATTR_CMNEXT_PRIVATESIZE = 0x00000008
_FSOPT_NOFOLLOW = 0x00000001
_FSOPT_ATTR_CMN_EXTENDED = 0x00000020


class _AttrList(ctypes.Structure):
    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16),
                ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32),
                ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32), ("forkattr", ctypes.c_uint32)]


_GETATTRLIST: Any = None


def _getattrlist() -> Any:
    global _GETATTRLIST
    if _GETATTRLIST is None:
        try:
            libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
            func = libc.getattrlist
            func.argtypes = [ctypes.c_char_p, ctypes.POINTER(_AttrList), ctypes.c_void_p, ctypes.c_size_t,
                             ctypes.c_uint32]
            func.restype = ctypes.c_int
            _GETATTRLIST = func
        except (OSError, AttributeError):
            _GETATTRLIST = False
    return _GETATTRLIST


def private_size(path: str) -> int | None:
    """``ATTR_CMNEXT_PRIVATESIZE`` of one file: the bytes only it holds. A clone, and a file a
    clone shares, read 0 (measured 4 Dec 2026). ``None`` when it cannot be read (not APFS)."""
    func = _getattrlist()
    if not func:
        return None
    attrs = _AttrList(_ATTR_BIT_MAP_COUNT, 0, _ATTR_CMN_RETURNED_ATTRS, 0, 0, 0, _ATTR_CMNEXT_PRIVATESIZE)
    buf = ctypes.create_string_buffer(64)
    try:
        done = func(os.fsencode(path), ctypes.byref(attrs), buf, 64, _FSOPT_NOFOLLOW | _FSOPT_ATTR_CMN_EXTENDED)
    except (ValueError, TypeError):
        return None
    if done != 0:
        return None
    forkattr = struct.unpack_from("<I", buf.raw, 20)[0]
    if not forkattr & _ATTR_CMNEXT_PRIVATESIZE:
        return None
    value = struct.unpack_from("<q", buf.raw, 24)[0]
    return value if value >= 0 else None


@dataclass
class _SizeWalk:
    """A resumable walk: regular files with one link, summed by private size."""

    pending: list[str]
    dev: int
    entries: list[str] = field(default_factory=list)
    """The entries of the folder being walked that are not lstat'd yet."""
    total: int = 0
    files: int = 0
    read_any: bool = False
    done: bool = False
    looked: int = 0
    """Every entry lstat'd so far."""
    key: str = ""
    """The hashed key of the row it was started for (:meth:`WorktreeEngine._size_key`)."""
    skip: frozenset[tuple[int, int]] = frozenset()
    """``(st_dev, st_ino)`` of folders the walk does not enter: the registered worktrees inside a
    ``.ccd-trash`` folder, which are rows of their own (SPEC 18.2)."""
    unread: bool = False
    """A folder's listing raised: what it holds was not measured. A ``.ccd-trash`` folder with
    one is not measured at all (:meth:`WorktreeEngine._walk_aside`)."""

    def figure(self) -> int | None:
        """At least this many bytes, or ``None`` when files were seen and none could be read
        (not APFS): an unread size is unknown, never zero."""
        if self.files and not self.read_any:
            return None
        return self.total


def _size_step(walk: _SizeWalk, budget_entries: int, lstat: Lstat, deadline: float = float("inf"),
               monotonic: Callable[[], float] = time.monotonic) -> None:
    """One pass of a size walk. Every entry it lstats counts against *budget_entries*, not only
    regular files: a pnpm ``node_modules`` of symlinks, or a deep tree of empty folders, costs
    an lstat each and would otherwise be walked to its end in one pass. It also stops at the
    slice's *deadline*. A folder left half-listed resumes at its next entry."""
    seen = 0
    while (walk.entries or walk.pending) and seen < budget_entries:
        if monotonic() >= deadline:
            break
        if not walk.entries:
            folder = walk.pending.pop()
            try:
                walk.entries = [entry.path for entry in os.scandir(folder)]
            except OSError:
                walk.unread = True
            continue
        path = walk.entries.pop()
        seen += 1
        walk.looked += 1
        try:
            st = lstat(path)
        except OSError:
            continue
        if st.st_dev != walk.dev:
            continue
        if stat_mod.S_ISDIR(st.st_mode):
            if (st.st_dev, st.st_ino) not in walk.skip:
                walk.pending.append(path)
        elif stat_mod.S_ISREG(st.st_mode):
            walk.files += 1
            if st.st_nlink != 1:
                continue
            size = private_size(path)
            if size is not None:
                walk.total += size
                walk.read_any = True
    if not walk.pending and not walk.entries:
        walk.done = True


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


@dataclass
class _Entry:
    """One registered worktree, as found. Paths live here and nowhere else."""

    token: str
    admin: str
    path: str
    common: str
    repo: str
    name: str


@dataclass
class _Reading:
    """What git said for one cache key. ``None`` fields could not be read."""

    key: tuple[Any, ...] | None
    """``None`` when the key itself could not be read (the admin HEAD): nothing was read, and
    the row is unknown rather than waiting for a read that can never happen."""
    changes: int | None
    ahead: int | None
    only_here: bool | None
    """``None`` when the read failed or was cut: unknown, never "on a branch"."""
    newest: float | None
    cut: bool = False
    """A call or the recency walk was cut short, or skipped, by the slice's budget rather than
    by the 10 s bound."""
    at: float = 0.0
    """The wall clock when it was read: past :data:`STATE_RECHECK_SECONDS` it is read again."""


@dataclass
class _Offer:
    """A verdict in hand. *key* is the row's state key and its state: a row whose state moved
    (clean to changes, say) is judged again even when git's files did not move."""

    key: tuple[Any, ...]
    verdict: WorktreeVerdict
    at: float


@dataclass(frozen=True)
class _SizeRecord:
    """A finished size walk: what ``worktree_sizes.json`` keeps per token. No path, no name: the
    key is a hash of the row's key (:meth:`WorktreeEngine._size_key`)."""

    key: str
    bytes: int | None
    """``None`` when files were seen and none could be read (not APFS): unknown, never zero."""
    entries: int
    at: float


@dataclass
class _AsideFolder:
    """One ``.ccd-trash`` folder found beside a repository (SPEC 18.2). Holds its path: never
    published or logged. Read-only: nothing here moves, renames or deletes anything of it."""

    path: str
    key: tuple[int, int, int]
    """``(st_dev, st_ino, st_mtime_ns)`` of the folder itself: a folder moved in or out changes
    its time, so its size is walked again."""
    count: int
    skip: frozenset[tuple[int, int]] = frozenset()
    """``(st_dev, st_ino)`` of the registered worktrees inside it: rows of their own, neither
    counted nor sized here (SPEC 18.2)."""
    walk: _SizeWalk | None = None
    size: int | None = None
    """The last finished walk's figure (``None``: not measured, never zero)."""
    size_key: str | None = None
    """The :attr:`mark` the finished figure was walked for; ``None`` when no walk has finished."""
    entries: int = 0
    """Entries the finished walk lstat'd."""
    at: float = 0.0

    @property
    def mark(self) -> str:
        """What a figure is good for: a hash of the folder's own ``(st_dev, st_ino,
        st_mtime_ns)`` and the registered worktrees it leaves out. Never a name or a path, so
        ``worktree_sizes.json`` may keep it; a figure whose mark no longer matches is walked
        again (a folder moved in or out changes the time; a registration that comes or goes
        changes what is left out)."""
        return hashlib.sha256(repr((self.key, sorted(self.skip))).encode("ascii")).hexdigest()[:16]


ASIDE_RECORD_PREFIX = "aside:"
"""The key under which ``worktree_sizes.json``'s rows keep a ``.ccd-trash`` folder's finished
figure, followed by its :attr:`_AsideFolder.mark`. A reader that knows only worktree tokens
drops these rows (they are not a token)."""


def _aside_count(path: str, name: str, skip: frozenset[tuple[int, int]] = frozenset()) -> int | None:
    """How many folders one ``.ccd-trash`` folder stands for, or ``None`` when it cannot be
    listed. One that holds ``.git`` is a moved worktree itself (the layout the earlier capacity
    plugin read: ``.ccd-trash-<x>`` beside the worktrees); a plain ``.ccd-trash`` is a container
    whose folders each count once, except a registered worktree (*skip*, by ``(st_dev,
    st_ino)``), which is a row of its own; any other ``.ccd-trash-<x>`` is one folder. Links
    inside are never followed and never counted."""
    try:
        with os.scandir(path) as listing:
            inside = list(listing)
    except OSError:
        return None
    if any(entry.name == ".git" for entry in inside):
        return 1
    if name != ASIDE_PREFIX:
        return 1
    count = 0
    for entry in inside:
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if (st.st_dev, st.st_ino) not in skip:
            count += 1
    return count


@dataclass(frozen=True)
class _Trashed:
    """Where the Trash put one folder. Holds paths: never published or logged."""

    token: str
    landed: str
    moved_at: float
    entry: _Entry
    ident: tuple[int, int] | None = None
    """``(st_dev, st_ino)`` of the item that landed, so Put back moves that item and not another
    of the same name trashed after the Trash was emptied. ``None`` when it could not be read."""


def _valid_trashed(rec: Any) -> bool:
    """A record :meth:`WorktreeEngine.import_trashed` may adopt: every field of the right type,
    and a token that is the hash of its own admin folder."""
    if not isinstance(rec, _Trashed) or not isinstance(rec.entry, _Entry):
        return False
    entry = rec.entry
    if not all(isinstance(v, str) and v for v in (rec.token, rec.landed, entry.token, entry.admin, entry.path,
                                                  entry.common, entry.repo, entry.name)):
        return False
    if isinstance(rec.moved_at, bool) or not isinstance(rec.moved_at, (int, float)):
        return False
    ident = rec.ident
    if ident is not None and not (isinstance(ident, tuple) and len(ident) == 2
                                  and all(isinstance(v, int) and not isinstance(v, bool) for v in ident)):
        return False
    return rec.token == entry.token == token_for(entry.admin)


def _put_back_refusal(landed: str, old: str, admin: str, ident: tuple[int, int] | None, lstat: Lstat,
                      *, check_ident: bool = True) -> str:
    """``''`` when a folder at *landed* may move back to *old*, else a Put back refusal code
    (``worktrees_trash.PUT_BACK_REFUSALS``). Git's record is read by the same reader discovery
    and the judge use, so the move and the verdict cannot read one file two ways."""
    try:
        st = lstat(landed)
    except OSError:
        return "trash_item_gone"
    if check_ident and (ident is None or (st.st_dev, st.st_ino) != tuple(ident)):
        return "trash_item_gone"  # another item now sits where ours landed
    registered = _worktree_path_of_admin(admin) if os.path.isdir(admin) else None
    if registered is None or _real(registered) != _real(old):
        return "registration_gone"
    if os.path.lexists(old):
        return "place_taken"
    return ""


class WorktreeEngine:
    """Owns the paths; nothing it publishes holds one.

    Drive it from one worker thread: :meth:`discover` every 10 minutes, :meth:`read_slice`
    as often as the worker likes (each call stays inside its budget and resumes where the
    last stopped), :meth:`judge` immediately before a move. Every effect on the world is
    injected: *runner* (git), *table* (the process table, :mod:`cc_usage_widget.procs`),
    *lstat*, the wall *clock* and the *monotonic* clock for budgets."""

    def __init__(
        self,
        *,
        runner: Runner | None = None,
        table: Any = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        lstat: Lstat = os.lstat,
        codex_root: str | None = None,
        root: str = "",
        trash_dir: str | None = None,
        own_pid: int | None = None,
        git_timeout: float = GIT_TIMEOUT_SECONDS,
        size_files_per_pass: int = SIZE_FILES_PER_PASS,
        walk_entry_budget: int = WALK_ENTRY_BUDGET,
        app_registry: Callable[[], tuple[tuple[str, ...], tuple[str, ...]] | None] | None = None,
    ) -> None:
        self._runner: Runner = runner or default_runner
        if app_registry is None:
            # Under the test switch no engine reads the person's own registry by default.
            testing = str(os.environ.get("CC_USAGE_WIDGET_NO_REVEAL", "") or "").strip()
            app_registry = _no_app_registry if testing else read_app_registry
        self._app_registry: AppRegistry = app_registry
        self._table = table
        self._clock = clock
        self._monotonic = monotonic
        self._lstat = lstat
        self._codex_root = os.path.expanduser("~/.codex/worktrees") if codex_root is None else codex_root
        self._root = root or ""
        self._trash_dir = os.path.expanduser("~/.Trash") if trash_dir is None else trash_dir
        self._own_pid = os.getpid() if own_pid is None else int(own_pid)
        self._git_timeout = float(git_timeout)
        self._size_budget = max(1, int(size_files_per_pass))
        self._walk_budget = max(1, int(walk_entry_budget))
        self._entries: dict[str, _Entry] = {}
        self._commons: dict[str, str] = {}
        self._defaults: dict[str, str | None] = {}
        self._cache: dict[str, _Reading] = {}
        self._offers: dict[str, _Offer] = {}
        self._sizes: dict[str, _SizeWalk] = {}
        """Size walks under way, by token."""
        self._size_done: dict[str, _SizeRecord] = {}
        """Finished size walks, by token (SPEC 15.5); saved by the job."""
        self._trashed: dict[str, _Trashed] = {}
        self._session_dirs: tuple[str, ...] = ()
        self._sessions: tuple[_Session, ...] = ()
        """The session registry's live sessions with their starts (SPEC 17.6's second source);
        :attr:`_session_dirs` is their folders, for rules 8 and discovery."""
        self._process_dirs: tuple[str, ...] = ()
        self._in_use: dict[str, str] = {}
        self._folded: list[tuple[str, str]] = []
        """Each worktree's folder, real and case-folded, read once per discovery: rule 7 compares a
        folder with every other one, and every row is judged now (SPEC 15.2), so reading them all
        again per judge would cost the square of the count."""
        self._app_listed: frozenset[str] = frozenset()
        self._app_leased: frozenset[str] = frozenset()
        self._sources: tuple[str, ...] = ()
        self._notes: tuple[str, ...] = ()
        self._root_commons: tuple[str, ...] = ()
        self._root_walked_at: float | None = None
        self._queue: list[str] = []
        self._strikes: set[str] = set()
        self._discovered = False
        self._session_share: tuple[int, list[tuple[float, _SessionScan | None]]] | None = None
        """While a slice judges its rows: the judging thread and the one shared walk of the
        process table for SPEC 17.6 (empty until the first verdict walks it, with the monotonic
        time it was taken). ``None`` outside a slice: then every verdict walks afresh."""
        self._aside: dict[str, _AsideFolder] = {}
        """The ``.ccd-trash`` folders found at the last discovery, by real path (SPEC 18.2)."""
        self._created: dict[str, float | None] = {}
        """Each worktree's creation time (:attr:`Worktree.created`), read once per discovery: the
        token's mapping moves only at a discovery, and a folder made in its place between two is
        told apart by the move, which reads the time again (:meth:`created_of`)."""
        self._aside_saved: dict[str, tuple[int | None, int, float]] = {}
        """Finished ``.ccd-trash`` figures from ``worktree_sizes.json``, by their mark: ``(bytes,
        entries, at)``. A folder found with that mark takes its figure instead of a new walk."""

    # -- discovery ---------------------------------------------------------

    def discover(
        self,
        session_dirs: Iterable[Any],
        process_dirs: Iterable[str | None],
        *,
        app_listed: Iterable[str] = (),
        app_leased: Iterable[str] = (),
    ) -> None:
        """Find every repository the sources lead to and enumerate its worktrees from git's
        files. *session_dirs* are live sessions: ``(folder, start)`` pairs from the session
        registry, or bare folders of unknown start (see :func:`_sessions_of`); *process_dirs* every process's
        folder; *app_listed* and *app_leased* are worktree folders a caller knows the desktop
        app lists and keeps, added to what the engine's own registry reader returns now. State
        that belongs to a worktree no longer registered is dropped here, so the engine's memory
        follows what exists."""
        self._sessions = _sessions_of(session_dirs)
        sessions = tuple(folder for folder, _start in self._sessions)
        processes = tuple(d for d in process_dirs if isinstance(d, str) and d)
        self._session_dirs, self._process_dirs = sessions, processes
        notes: list[str] = []
        registry = self._registry_now()
        if registry is None:
            registry = ((), ())
            notes.append("the desktop app's list of worktrees could not be read")
        listed = [*app_listed, *registry[0]]
        leased = [*app_leased, *registry[1]]
        self._app_listed = frozenset(_fold(p) for p in listed if isinstance(p, str) and p)
        self._app_leased = frozenset(_fold(p) for p in leased if isinstance(p, str) and p)
        sources: list[str] = []
        commons: dict[str, str] = {}
        memo: dict[str, str | None] = {}

        def add(source: str, common: str | None) -> None:
            if not common:
                return
            real = _real(common)
            if real not in commons:
                commons[real] = common
            if source not in sources:
                sources.append(source)

        for source, dirs in (("sessions", sessions), ("processes", processes)):
            for folder in dict.fromkeys(dirs):
                add(source, self._walk_up(folder, memo))
        if self._codex_root and os.path.isdir(self._codex_root):
            for found in self._scan(self._codex_root, 3):
                add("codex", found)
        if self._root:
            now = self._clock()
            if self._root_walked_at is None or now - self._root_walked_at >= ROOT_WALK_SECONDS:
                if os.path.isdir(self._root):
                    self._root_commons = tuple(self._scan(self._root, ROOT_WALK_DEPTH))
                else:
                    self._root_commons = ()
                    notes.append("the folder set to be walked could not be read")
                self._root_walked_at = now
            for found in self._root_commons:
                add("root", found)
        for folder in self._app_listed | self._app_leased:
            add("app", self._walk_up(folder, memo))

        entries: dict[str, _Entry] = {}
        for real_common, common in commons.items():
            repo = _repo_name(common)
            try:
                ids = sorted(os.listdir(os.path.join(common, "worktrees")))
            except OSError:
                continue
            for admin_id in ids:
                admin = os.path.join(common, "worktrees", admin_id)
                path = _worktree_path_of_admin(admin)
                if path is None:
                    continue
                token = token_for(admin)
                entries[token] = _Entry(token, admin, path, real_common, repo, os.path.basename(path) or "?")
        self._entries = entries
        self._folded = sorted((_fold(entry.path), token) for token, entry in entries.items())
        self._created = {token: self._created_at(entry) for token, entry in entries.items()}
        self._commons = {c: c for c in commons}
        self._defaults = {c: self._default_tip(c) for c in commons}
        live = set(entries)
        for store in (self._cache, self._offers, self._sizes, self._size_done):
            for token in [t for t in store if t not in live]:
                del store[token]
        self._strikes &= live
        for token in [t for t in self._cache if self._cache[t].changes is None or self._cache[t].ahead is None]:
            del self._cache[token]  # an unknown reading is tried again once per discovery
        # A record is dropped when Put back can no longer work: the Trash no longer holds the folder,
        # or git's record of it is gone (a prune). Not because this engine's sources no longer reach
        # its repository: a new worktree_root must not cost a folder its way back.
        for token in [t for t, rec in self._trashed.items()
                      if not os.path.lexists(rec.landed) or not os.path.isdir(rec.entry.admin)]:
            del self._trashed[token]
        self._in_use = self._in_use_map(entries)
        self._find_aside(commons.values(), entries.values())
        self._sources = tuple(sources)
        self._notes = tuple(notes)
        self._queue = sorted(entries)
        self._discovered = True

    def set_session_dirs(self, dirs: Iterable[Any]) -> None:
        """Replace the live sessions that rule 8 and SPEC 17.6 read at the judge: ``(folder,
        start)`` pairs or bare folders, as :meth:`discover` takes them. Discovery runs every 10
        minutes, the worker learns the sessions on every pass: without this a session that
        opened in a folder since the last discovery would not keep it at the click."""
        self._sessions = _sessions_of(dirs)
        self._session_dirs = tuple(folder for folder, _start in self._sessions)

    def _registry_now(self) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
        """The desktop app's registry, read now; ``None`` when it could not be read or the
        reader broke or answered in another shape."""
        try:
            found = self._app_registry()
        except Exception:  # noqa: BLE001 - a broken reader is a failed read, never a crash
            return None
        if not (isinstance(found, tuple) and len(found) == 2
                and all(isinstance(part, (tuple, list)) for part in found)):
            return None
        return tuple(str(p) for p in found[0] if p), tuple(str(p) for p in found[1] if p)

    def _walk_up(self, folder: str, memo: dict[str, str | None]) -> str | None:
        current = _real(folder)
        seen: list[str] = []
        for _ in range(128):
            if current in memo:
                found = memo[current]
                break
            seen.append(current)
            if os.path.lexists(os.path.join(current, ".git")):
                found = _common_for(current)
                break
            parent = os.path.dirname(current)
            if parent == current:
                found = None
                break
            current = parent
        else:
            found = None
        for item in seen:
            memo[item] = found
        return found

    def _scan(self, top: str, depth: int) -> list[str]:
        """Repositories under *top*, *depth* levels at most, symlinks not followed."""
        found: list[str] = []
        stack = [(top, 0)]
        while stack:
            folder, level = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            if any(e.name == ".git" for e in entries):
                common = _common_for(folder)
                if common:
                    found.append(common)
            if level >= depth:
                continue
            for entry in entries:
                if entry.name in (".git", "node_modules"):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((entry.path, level + 1))
                except OSError:
                    continue
        return found

    def _in_use_map(self, entries: Mapping[str, _Entry]) -> dict[str, str]:
        """token -> the evidence of whoever works inside it, sessions before processes."""
        by_path = {_fold(e.path): t for t, e in entries.items()}
        used: dict[str, str] = {}
        for evidence, dirs in ((EVIDENCE_SESSION, self._session_dirs), (EVIDENCE_PROCESS, self._process_dirs)):
            for folder in dict.fromkeys(dirs):
                current = _fold(folder)
                for _ in range(128):
                    token = by_path.get(current)
                    if token is not None and token not in used:
                        used[token] = evidence
                    parent = os.path.dirname(current)
                    if parent == current:
                        break
                    current = parent
        return used

    def _find_aside(self, commons: Iterable[str], entries: Iterable[_Entry]) -> None:
        """Find the ``.ccd-trash`` folders beside the repositories this discovery holds (SPEC
        18.2): listed in each main checkout, its ``.claude/worktrees`` and ``.worktrees``, and
        the folder each registered worktree sits in. No new search of the disk: one listing of
        each of those known folders. A ``.ccd-trash`` that is a link is not one (never followed
        out of its place); two names for one folder count once. A folder whose key did not move
        keeps its walk and its figure.

        A folder under ``.ccd-trash`` that git still registers as a worktree (an earlier tool
        used ``git worktree move``) is an ordinary worktree: a row, judged and named as every
        row is. It is not in this line as well: a ``.ccd-trash-<x>`` that is one is left out,
        and a container neither counts nor sizes one inside it."""
        registered = frozenset(place for place, _token in self._folded)
        places: dict[str, None] = {}
        for common in commons:
            main = _main_checkout(common)
            if main:
                for place in (main, os.path.join(main, ".claude", "worktrees"), os.path.join(main, ".worktrees")):
                    places.setdefault(place, None)
        for entry in entries:
            places.setdefault(os.path.dirname(entry.path), None)
        found: dict[str, _AsideFolder] = {}
        seen: set[tuple[int, int]] = set()
        old = {(f.key[0], f.key[1]): f for f in self._aside.values()}
        for place in places:
            try:
                with os.scandir(place) as listing:
                    names = [e for e in listing if e.name.startswith(ASIDE_PREFIX)]
            except OSError:
                continue
            for item in names:
                try:
                    if not item.is_dir(follow_symlinks=False):
                        continue
                    st = self._lstat(item.path)
                except OSError:
                    continue
                if not stat_mod.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
                folded = _fold(item.path)
                if folded in registered:
                    continue  # a registered worktree: a row, not something moved aside
                skip = self._idents([self._entries[token].path for spot, token in self._folded
                                     if _inside(spot, folded)])
                count = _aside_count(item.path, item.name, skip)
                if count is None:
                    continue  # the read did not get there: not in the line, never a guess
                key = (st.st_dev, st.st_ino, st.st_mtime_ns)
                folder = old.get((st.st_dev, st.st_ino))
                if folder is None:
                    folder = _AsideFolder(item.path, key, count, skip)
                else:
                    folder.path, folder.key, folder.count, folder.skip = item.path, key, count, skip
                self._adopt_saved_aside(folder)
                found[item.path] = folder
        self._aside = found

    def _idents(self, places: Iterable[str]) -> frozenset[tuple[int, int]]:
        """``(st_dev, st_ino)`` of the registered worktree folders at *places* (as git records
        them, never case-folded: on a case-sensitive volume a folded path is another one) that stand as
        folders (a dangling registration has nothing there to leave out). Read only for the few
        inside a ``.ccd-trash`` folder, so discovery reads no more of the disk otherwise."""
        found: set[tuple[int, int]] = set()
        for place in places:
            try:
                st = self._lstat(place)
            except OSError:
                continue
            if stat_mod.S_ISDIR(st.st_mode):
                found.add((st.st_dev, st.st_ino))
        return frozenset(found)

    def _adopt_saved_aside(self, folder: _AsideFolder) -> None:
        """Give *folder* the figure ``worktree_sizes.json`` kept for its mark, unless a walk of
        this engine already finished for that mark (its own figure stands)."""
        mark = folder.mark
        if folder.size_key == mark:
            return
        saved = self._aside_saved.get(mark)
        if saved is not None:
            folder.size, folder.entries, folder.at = saved
            folder.size_key = mark

    def _aside_due(self, folder: _AsideFolder, now: float) -> bool:
        return folder.size_key != folder.mark or not 0.0 <= now - folder.at < SIZE_RECHECK_SECONDS

    def _aside_now(self, now: float) -> Aside | None:
        """What :attr:`WorktreeSnapshot.aside` holds now: the count found at discovery and the
        figures the size walk has read. ``None`` when no ``.ccd-trash`` folder was found; one
        that could not be listed is not in the line (the read did not get there).

        A folder whose contents could not be read (a listing that raised, or a finished walk
        that gave no figure) is not measured: it stays in the count, adds nothing to the figure
        and makes the line partial, so it reads "at least" and never "0 MB" for it. With no
        folder measured the figure is ``None``."""
        if not self._aside:
            return None
        figures: list[int] = []
        partial = False
        for folder in self._aside.values():
            walk = folder.walk
            if walk is not None and walk.key == folder.mark:
                # A walk that has read no file yet has no figure: "at least 0 B" would be a guess.
                figure = walk.figure() if walk.files and not walk.unread and _getattrlist() else None
                if figure is None and folder.size_key is not None:
                    figure = folder.size  # the last finished walk's, until this one reads more
                partial = True
            elif folder.size_key is not None:
                figure = folder.size
                partial = partial or figure is None or self._aside_due(folder, now)
            else:
                figure = None
                partial = True
            if figure is not None:
                figures.append(figure)
        size = sum(figures) if figures else None
        return Aside(sum(f.count for f in self._aside.values()), size, partial)

    def _walk_aside(self, deadline: float, entries_left: int, now: float) -> tuple[int, int]:
        """Walk the ``.ccd-trash`` folders that are due, by the rules of 15.5, inside what is left
        of :meth:`walk_sizes`'s budget. Returns ``(still due, entries left)``. A folder that is
        gone or is no longer a folder (a link put in its place) is walked no more."""
        due = [(place, f) for place, f in self._aside.items() if self._aside_due(f, now)]
        finished = 0
        for place, folder in due:
            if self._monotonic() >= deadline or entries_left <= 0:
                break
            mark = folder.mark
            walk = folder.walk
            if walk is None or walk.key != mark:
                try:
                    st = self._lstat(folder.path)
                except OSError:
                    st = None
                if st is None or not stat_mod.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != folder.key[:2]:
                    del self._aside[place]  # gone, or something else stands there: out of the line
                    finished += 1
                    continue
                walk = _SizeWalk([folder.path], st.st_dev, key=mark, skip=folder.skip)
                folder.walk = walk
            before = walk.looked
            _size_step(walk, entries_left, self._lstat, deadline, self._monotonic)
            entries_left -= walk.looked - before
            if walk.done:
                # A listing that raised left contents unmeasured: no figure, never a zero for them.
                folder.size = walk.figure() if not walk.unread and _getattrlist() else None
                folder.size_key, folder.entries, folder.at, folder.walk = mark, walk.looked, now, None
                finished += 1
        return len(due) - finished, entries_left

    def _git(self, args: Sequence[str], cwd: str, timeout: float | None = None) -> tuple[int, str] | None:
        limit = self._git_timeout if timeout is None else max(0.0, min(self._git_timeout, timeout))
        try:
            done = self._runner([*GIT_FLAGS, *args], cwd, limit)
        except Exception:  # noqa: BLE001 - a broken runner is a failed read, never a crash
            return None
        if not (isinstance(done, tuple) and len(done) == 2 and isinstance(done[0], int)):
            return None
        return done[0], str(done[1] or "")

    def _default_tip(self, common: str, timeout: float | None = None) -> str | None:
        """The default branch's commit as last fetched: ``origin/HEAD``, else ``main``, else
        ``master``. No fetch: a stale one under-offers, which is safe."""
        refs = ("refs/remotes/origin/HEAD", "refs/heads/main", "refs/heads/master")
        done = self._git(["--git-dir", common, "for-each-ref", "--format=%(refname) %(objectname)", *refs],
                         common, timeout)
        if done is None or done[0] != 0:
            return None
        found = dict(line.split(" ", 1) for line in done[1].splitlines() if " " in line)
        for ref in refs:
            if found.get(ref):
                return found[ref].strip()
        return None

    # -- the state reader ----------------------------------------------------

    def _key(self, entry: _Entry) -> tuple[Any, ...] | None:
        head = _head_of(entry.admin)
        if head is None:
            return None
        def mtime(path: str) -> int:
            try:
                return os.stat(path).st_mtime_ns
            except OSError:
                return -1
        return (os.path.basename(entry.admin), head[0], mtime(os.path.join(entry.admin, "index")),
                mtime(entry.path), self._defaults.get(entry.common))

    def _read(self, entry: _Entry, key: tuple[Any, ...], deadline: float) -> _Reading:
        """Status and history for one worktree, each call bounded by what is left of the slice."""
        def left() -> float:
            return deadline - self._monotonic()
        read_at = self._clock()
        changes = ahead = None
        only_here: bool | None = None
        cut = False

        def call(args: list[str]) -> tuple[int, str] | None:
            nonlocal cut
            limit = left()
            if limit <= 0:
                cut = True
                return None
            done = self._git(args, entry.path, limit)
            if done is None and limit < self._git_timeout:
                cut = True
            return done

        status = call(["status", "--porcelain", "--untracked-files=all"])
        if status is not None and status[0] == 0:
            changes = sum(1 for line in status[1].splitlines() if line.strip())
        default = self._defaults.get(entry.common)
        head = _head_of(entry.admin)
        if default and changes is not None:
            counted = call(["rev-list", "--count", f"{default}..HEAD"])
            if counted is not None and counted[0] == 0 and counted[1].strip().isdigit():
                ahead = int(counted[1].strip())
        if ahead and head is not None:
            if not head[1]:
                only_here = False  # on a branch: its commits are on that branch
            else:
                refs = call(["for-each-ref", "--contains", "HEAD", "--count=1", "--format=%(refname)",
                             "refs/heads", "refs/tags", "refs/remotes"])
                if refs is not None and refs[0] == 0:
                    only_here = not refs[1].strip()
        newest = None
        if not cut:  # a slice already out of time does not start a walk it would throw away
            newest, walk_cut = self._newest(entry, deadline)
            cut = cut or walk_cut
        return _Reading(key, changes, ahead, only_here, newest, cut, read_at)

    def _newest(self, entry: _Entry, deadline: float = float("inf")) -> tuple[float | None, bool]:
        """``(newest mtime, cut)``: the newest mtime of a file in the folder (caches skipped) or
        of its admin folder (``logs/`` skipped: ``git gc`` rewrites every worktree's reflog with
        no new work, ``wt-gc.sh`` lines 131-137). The mtime is ``None`` when the walk ran past its
        entry budget, or past the slice's *deadline* (then ``cut`` is True and the reading is
        retried like any cut one): a partial walk would be a guessed age."""
        newest = 0.0
        seen = 0
        for top, skip in ((entry.path, _EXCLUDED_FROM_RECENT), (entry.admin, ("logs",))):
            stack = [top]
            while stack:
                folder = stack.pop()
                try:
                    items = list(os.scandir(folder))
                except OSError:
                    continue
                for item in items:
                    if self._monotonic() >= deadline:
                        return None, True
                    seen += 1
                    if seen > self._walk_budget:
                        return None, False
                    try:
                        if item.is_dir(follow_symlinks=False):
                            if item.name not in skip:
                                stack.append(item.path)
                            continue
                        newest = max(newest, self._lstat(item.path).st_mtime)
                    except OSError:
                        continue
        return (newest or None), False

    def _state_of(self, entry: _Entry, reading: _Reading | None, now: float) -> Worktree:
        maker = self._maker(entry)
        base = dict(token=entry.token, repo=entry.repo, name=entry.name, maker=maker,
                    created=self._created.get(entry.token))
        if entry.token in self._in_use:
            return Worktree(state="in_use", evidence=self._in_use[entry.token], **base)
        if _fold(entry.path) in self._app_leased:
            return Worktree(state="leased", evidence=EVIDENCE_LEASED, **base)
        if os.path.lexists(os.path.join(entry.admin, "locked")):
            return Worktree(state="locked", evidence=EVIDENCE_LOCKED, **base)
        if not os.path.lexists(entry.path):
            return Worktree(state="gone", evidence=EVIDENCE_GONE, **base)
        if reading is None:
            return Worktree(state="unknown", evidence=EVIDENCE_NOT_READ, **base)
        age = None if reading.newest is None else max(0.0, now - reading.newest)
        more = dict(changes=reading.changes, ahead=reading.ahead, age_seconds=age)
        if age is not None and age < RECENT_SECONDS:
            return Worktree(state="recent", evidence=evidence_recent(age), **base, **more)
        if reading.changes is None:
            return Worktree(state="unknown", evidence=EVIDENCE_UNKNOWN, **base, **more)
        if reading.changes > 0:
            return Worktree(state="changes", evidence=evidence_changes(reading.changes), **base, **more)
        if reading.ahead is None:
            return Worktree(state="unknown", evidence=EVIDENCE_UNKNOWN, **base, **more)
        if reading.ahead > 0:
            if reading.only_here is None:
                # Whether any branch holds those commits could not be read: "not in main" would
                # guess away the most at-risk state, "only this folder holds them".
                return Worktree(state="unknown", evidence=EVIDENCE_UNKNOWN, **base, **more)
            if reading.only_here:
                return Worktree(state="only_here", evidence=evidence_only_here(reading.ahead), **base, **more)
            return Worktree(state="unmerged", evidence=evidence_unmerged(reading.ahead), **base, **more)
        if age is None:
            # Whether anything in it changed in the last two hours could not be read (the walk was
            # cut): "merged" would call it finished on a guess.
            return Worktree(state="unknown", evidence=EVIDENCE_UNKNOWN, **base, **more)
        return Worktree(state="merged", evidence=EVIDENCE_MERGED, **base, **more)

    def _maker(self, entry: _Entry) -> str:
        """From where it lives, never guessed (SPEC 14.3). Claude Code's place is compared
        without case folding: a match here grants rule 2, and on a case-sensitive volume
        ``<repo>/.Claude/Worktrees`` is not the folder Claude Code made."""
        folded = _fold(entry.path)
        main = _main_checkout(entry.common)
        if main is not None and _same_place(os.path.dirname(entry.path), os.path.join(main, ".claude", "worktrees")):
            return "claude_code"
        if self._codex_root and _inside(folded, _fold(self._codex_root)) and folded != _fold(self._codex_root):
            return "codex"
        if folded in self._app_listed or folded in self._app_leased:
            return "app"
        return "unknown"

    def read_slice(self, budget_seconds: float = SLICE_SECONDS) -> WorktreeSnapshot:
        """Read what moved, inside *budget_seconds*, and return everything known so far.

        Status and history are read again for a worktree whose key (admin id, HEAD, index
        time, folder time, and the default branch's tip) moved, and for one whose reading is
        older than :data:`STATE_RECHECK_SECONDS` (the key misses an edit in a subfolder). The
        oldest readings go first, a reading cut by the last slice before them, and every read
        stays inside this slice's budget. A worktree whose key cannot be read is unknown, never
        "not read yet". A slice that runs out of time returns with ``partial`` set and the
        next call resumes where it stopped. Each git call gets what is left of the budget and
        at most 10 s; a call cut short is a time-out, and a time-out is unknown."""
        start = self._monotonic()
        deadline = start + max(0.0, float(budget_seconds))
        now = self._clock()
        if not self._discovered:
            return WorktreeSnapshot(read_at=now, ok=False, notes=("not searched yet",))

        def order(token: str) -> tuple[bool, float, str]:
            cached = self._cache.get(token)
            return token not in self._strikes, (cached.at if cached is not None else float("-inf")), token

        waiting = sorted(self._queue, key=order)
        done: list[str] = []
        for token in waiting:
            if self._monotonic() >= deadline:
                break
            entry = self._entries.get(token)
            if entry is None or not os.path.lexists(entry.path) or token in self._trashed:
                done.append(token)
                continue
            key = self._key(entry)
            cached = self._cache.get(token)
            if key is None:
                # Its admin HEAD cannot be read: there is nothing to read with, so the row is
                # unknown now, and an unreadable admin folder cannot keep every snapshot partial.
                if cached is None or cached.key is not None:
                    self._cache[token] = _Reading(None, None, None, None, None, at=now)
                self._strikes.discard(token)
            elif cached is None or cached.key != key or not 0.0 <= now - cached.at < STATE_RECHECK_SECONDS:
                reading = self._read(entry, key, deadline)
                if reading.cut and token not in self._strikes:
                    # Cut by this slice's budget: it leads the next slice, once. Cut again, it is
                    # kept with what it could read (unknown for the rest) and tried again when
                    # its key moves, at the next discovery when status or history is unknown,
                    # or after STATE_RECHECK_SECONDS.
                    self._strikes.add(token)
                    break
                self._strikes.discard(token)
                self._cache[token] = reading
            done.append(token)
        finished = set(done)
        self._queue = [t for t in waiting if t not in finished]
        if not self._queue:
            self._queue = sorted(self._entries)
            complete = True
        else:
            complete = False
        rows: dict[str, Worktree] = {}
        unread = 0
        for token in sorted(self._entries):
            entry = self._entries[token]
            if token in self._trashed:
                continue
            item = self._state_of(entry, self._cache.get(token), now)
            if item.evidence == EVIDENCE_NOT_READ:
                unread += 1
            rows[token] = item
        unjudged = self._apply_verdicts(rows, deadline)
        sizes_left = self._apply_sizes(rows, now)
        items = list(rows.values())
        order = {state: i for i, state in enumerate(WORKTREE_STATES)}
        items.sort(key=lambda w: (order.get(w.state, len(order)), w.repo, w.name, w.token))
        notes = list(self._notes)
        if unread:
            notes.append(f"{unread} not read yet")
        if unjudged:
            notes.append(f"{unjudged} not judged yet")
        trashed = tuple(
            TrashedWorktree(rec.token, rec.entry.repo, rec.entry.name, rec.moved_at)
            for rec in sorted(self._trashed.values(), key=lambda r: r.moved_at)
        )
        holding = {entry.common for token, entry in self._entries.items() if token not in self._trashed}
        return WorktreeSnapshot(
            read_at=now, ok=True, repos=len(self._commons), sources=self._sources, items=tuple(items),
            trashed=trashed, partial=bool(unread) or bool(unjudged) or not complete, notes=tuple(notes),
            repos_holding=len(holding), sizes_left=sizes_left, aside=self._aside_now(now),
            counts_why=_counts_why(items),
        )

    # -- verdicts for every row that could have a tier (SPEC 15.2) ----------------

    def _apply_verdicts(self, rows: dict[str, Worktree], deadline: float) -> int:
        """Give every row in :data:`JUDGED_STATES` its verdict; return how many are left
        without one.

        A verdict in hand for the row's key and state costs no git call and is applied whatever
        is left of the slice, so an offered row never vanishes for one snapshot; one older than
        its recheck (:data:`OFFER_RECHECK_SECONDS` for an offered row,
        :data:`VERDICT_RECHECK_SECONDS` for the rest) is still applied and judged again while
        the slice has time, the oldest first. A row with none (or whose key or state moved) is
        judged while the slice has time, the clean ones (merged, unmerged) before the rest, and
        one per slice even when it has none, so the judging always ends. Until it has, the read
        is not complete: a group with "0 may go" would be a count nobody took."""
        keys: dict[str, tuple[Any, ...]] = {}
        missing: list[tuple[int, str]] = []
        aged: list[tuple[float, str]] = []
        now = self._clock()
        for token, item in rows.items():
            if item.state not in JUDGED_STATES:
                continue
            key = (self._key(self._entries[token]) or (), item.state)
            keys[token] = key
            offer = self._offers.get(token)
            if offer is None or not _verdict_stands(offer, key):
                missing.append((0 if item.state in ("merged", "unmerged") else 1, token))
                continue
            rows[token] = _with_verdict(item, offer.verdict)
            recheck = OFFER_RECHECK_SECONDS if offer.verdict.offered else VERDICT_RECHECK_SECONDS
            if not 0.0 <= now - offer.at < recheck:
                aged.append((offer.at, token))
        unjudged = 0
        forced = False
        # SPEC 17.6's sessions are read once for the slice's verdicts, not once per row (about
        # 800 processes walked for each); the shared answer ends with the loop, an exception
        # included, so a judge outside a slice (the move) always reads the table afresh.
        self._session_share = (threading.get_ident(), [])
        try:
            for _group, token in sorted(missing):
                timely = self._monotonic() < deadline
                if timely or not forced:
                    forced = forced or not timely
                    rows[token] = _with_verdict(rows[token], self._judge_and_keep(token, keys[token]))
                else:
                    unjudged += 1
            for _at, token in sorted(aged):
                if self._monotonic() >= deadline:
                    break
                rows[token] = _with_verdict(rows[token], self._judge_and_keep(token, keys[token]))
        finally:
            self._session_share = None
        return unjudged

    def _judge_and_keep(self, token: str, key: tuple[Any, ...]) -> WorktreeVerdict:
        verdict = self.judge(token)
        self._offers[token] = _Offer(key, verdict, self._clock())
        return verdict

    # -- sizes for every row (SPEC 15.5) -----------------------------------------

    def _size_key(self, entry: _Entry | None) -> str | None:
        """A hash of the parts of the row's key that are about its own folder (admin id, HEAD,
        index time, folder time): the size file holds this and never a path, a branch or a
        name. The default branch's tip is left out, since a new commit on main changes no
        folder. ``None`` when the key cannot be read."""
        if entry is None:
            return None
        key = self._key(entry)
        if key is None:
            return None
        return hashlib.sha256(repr(key[:4]).encode("utf-8", "surrogateescape")).hexdigest()[:16]

    def _size_due(self, token: str, key: str, now: float) -> bool:
        rec = self._size_done.get(token)
        return rec is None or rec.key != key or not 0.0 <= now - rec.at < SIZE_RECHECK_SECONDS

    def _size_queue(self, now: float, only: frozenset[str] | None = None) -> list[str]:
        """The rows whose size is due, in the order SPEC 15.5 walks them: ``safe``, ``yours``,
        ``local``, ``work``, then kept rows (and rows with no verdict yet). With *only*, just the
        rows whose token is in it."""
        rank = {tier: i for i, tier in enumerate(WORKTREE_TIERS)}
        queue: list[tuple[int, str]] = []
        for token in sorted(self._entries):
            if only is not None and token not in only:
                continue
            entry = self._entries[token]
            if token in self._trashed or not os.path.lexists(entry.path):
                continue
            key = self._size_key(entry)
            if key is None or not self._size_due(token, key, now):
                continue
            offer = self._offers.get(token)
            tier = offer.verdict.tier if offer is not None else ""
            queue.append((rank.get(tier, len(rank)), token))
        return [token for _rank, token in sorted(queue)]

    def walk_sizes(self, budget_seconds: float = SIZE_STEP_SECONDS, *,
                   tokens: Iterable[str] | None = None) -> int:
        """Walk sizes for *budget_seconds* at most, in the order of :meth:`_size_queue`, and
        return how many rows are still due (of *tokens* alone when given: the command line
        sizes only the group it is about to move). Without *tokens*, the ``.ccd-trash`` folders
        of SPEC 18.2 are walked after every row, inside the same budget, and count as due too. A walk resumes where it stopped; one whose
        row's key moved starts again. The job paces the calls (at most 2 s in any 10 s, none
        while the Mac's answer for memory is no); this only keeps inside the budget it is given
        and the per-call entry cap.

        The count is the queue this call started from less the walks it finished, with no
        second pass over every row after the budget is spent (a HEAD read, two stats and a hash
        each): :meth:`read_slice` counts the due rows again anyway."""
        deadline = self._monotonic() + max(0.0, float(budget_seconds))
        now = self._clock()
        entries_left = self._size_budget
        only = None if tokens is None else frozenset(t for t in tokens if isinstance(t, str))
        queue = self._size_queue(now, only)
        finished = 0
        for token in queue:
            if self._monotonic() >= deadline or entries_left <= 0:
                break
            entry = self._entries[token]
            key = self._size_key(entry)
            if key is None:
                finished += 1  # its key is gone since the queue was made: not due any more
                continue
            walk = self._sizes.get(token)
            if walk is None or walk.key != key:
                try:
                    st = self._lstat(entry.path)
                except OSError:
                    continue
                if not stat_mod.S_ISDIR(st.st_mode):
                    # A link or a file where the folder was: nothing of its own to measure.
                    self._sizes.pop(token, None)
                    self._size_done[token] = _SizeRecord(key, None, 0, now)
                    finished += 1
                    continue
                walk = _SizeWalk([entry.path], st.st_dev, key=key)
                self._sizes[token] = walk
            before = walk.looked
            _size_step(walk, entries_left, self._lstat, deadline, self._monotonic)
            entries_left -= walk.looked - before
            if walk.done:
                # A listing that raised left part of the folder unmeasured: the row's size is
                # unknown, never a part drawn as the whole and never zero (the moved-aside
                # line's rule, 18.2). Its group then totals as a floor.
                figure = walk.figure() if not walk.unread and _getattrlist() else None
                self._size_done[token] = _SizeRecord(key, figure, walk.looked, now)
                del self._sizes[token]
                finished += 1
        left = len(queue) - finished
        if only is None:
            # The .ccd-trash folders (SPEC 18.2) after every row, inside the same budget and entry
            # cap: the job never calls this while the Mac's answer for memory is no, so neither
            # is walked during the hold. Not when only some rows were asked for.
            if left == 0:
                left, _entries = self._walk_aside(deadline, entries_left, now)
            else:
                left += sum(1 for folder in self._aside.values() if self._aside_due(folder, now))
        return left

    def _apply_sizes(self, rows: dict[str, Worktree], now: float) -> int:
        """Put the size each row has on it and return how many are due. A finished walk for the
        row's key is the figure; a walk under way gives its figure so far, marked partial; a
        finished walk for an older key is shown, marked partial, until the new one ends. A row
        the walk has not reached keeps ``None``: unknown, never zero."""
        left = 0
        for token, item in rows.items():
            entry = self._entries[token]
            if not os.path.lexists(entry.path):
                continue
            key = self._size_key(entry)
            if key is None:
                continue
            if self._size_due(token, key, now):
                left += 1
            rec = self._size_done.get(token)
            walk = self._sizes.get(token)
            if rec is not None and rec.key == key:
                rows[token] = _replace(item, size_min=rec.bytes, size_partial=False)
            elif walk is not None and walk.key == key:
                figure = walk.figure() if _getattrlist() else None
                rows[token] = _replace(item, size_min=figure, size_partial=True)
            elif rec is not None:
                rows[token] = _replace(item, size_min=rec.bytes, size_partial=True)
        return left

    def export_sizes(self) -> dict[str, dict[str, Any]]:
        """The finished walks, for ``worktree_sizes.json``: per token its hashed key, bytes,
        entries and when. No path, no name, no branch. The ``.ccd-trash`` folders' finished
        figures ride along (SPEC 18.2), one row each under :data:`ASIDE_RECORD_PREFIX` and its
        mark, in the same shape: a panel restart does not walk them all again."""
        rows = {token: {"key": rec.key, "bytes": rec.bytes, "entries": rec.entries, "at": rec.at}
                for token, rec in sorted(self._size_done.items())}
        for folder in sorted(self._aside.values(), key=lambda f: f.mark):
            mark = folder.mark
            if folder.size_key == mark:
                rows[ASIDE_RECORD_PREFIX + mark] = {"key": mark, "bytes": folder.size, "entries": folder.entries,
                                                    "at": folder.at}
        return rows

    def import_sizes(self, rows: Any) -> int:
        """Adopt what :meth:`export_sizes` gave, from the file of an earlier run. A row that is
        not one (a wrong type, a token or key of another shape, a negative figure, an ``aside:``
        row whose key is not the mark in its name) is dropped; a token this engine already
        measured keeps its own, and so does a ``.ccd-trash`` folder whose walk finished here for
        its mark. An ``aside:`` figure is given to the folder with that mark when discovery finds
        it, never to another. Returns how many were adopted.
        Never raises: a broken file is a size not read yet."""
        adopted = 0
        try:
            pairs = list(rows.items()) if isinstance(rows, Mapping) else []
        except Exception:  # noqa: BLE001 - see the docstring
            return 0
        for token, row in pairs:
            try:
                aside = isinstance(token, str) and token.startswith(ASIDE_RECORD_PREFIX)
                if not (isinstance(token, str) and (aside or TOKEN_RE.fullmatch(token)) and isinstance(row, Mapping)):
                    continue
                key, size, entries, at = row.get("key"), row.get("bytes"), row.get("entries"), row.get("at")
                if aside and key != token[len(ASIDE_RECORD_PREFIX):]:
                    continue  # a mark that is not its own row's: not one
                if not (isinstance(key, str) and _SIZE_KEY_RE.fullmatch(key)):
                    continue
                if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
                    continue
                if isinstance(entries, bool) or not isinstance(entries, int) or entries < 0:
                    continue
                if isinstance(at, bool) or not isinstance(at, (int, float)) or not at == at or at in (
                        float("inf"), float("-inf")):
                    continue
                if aside:
                    if key in self._aside_saved:
                        continue
                    self._aside_saved[key] = (size, entries, float(at))
                    for folder in self._aside.values():
                        self._adopt_saved_aside(folder)
                    adopted += 1
                    continue
                if token in self._size_done:
                    continue
                self._size_done[token] = _SizeRecord(key, size, entries, float(at))
                adopted += 1
            except Exception:  # noqa: BLE001 - see the docstring
                continue
        return adopted

    # -- the rule for the Trash ---------------------------------------------

    def judge(self, token: str) -> WorktreeVerdict:
        """A fresh read of every rule of SPEC 14.4 for one folder, now. Never raises."""
        try:
            return self._judge(str(token or ""))
        except Exception:  # noqa: BLE001 - a verdict that cannot be formed is "not offered"
            entry = self._entries.get(str(token or ""))
            return _verdict(str(token or ""), entry, {rule: None for rule in TRASH_RULES}, "status_unreadable")

    def _judge(self, token: str) -> WorktreeVerdict:
        entry = self._entries.get(token)
        checks: dict[str, bool | None] = {rule: None for rule in TRASH_RULES}
        if entry is None:
            return _verdict(token, None, checks, "gone")

        def early(code: str) -> WorktreeVerdict:
            # A panel that cannot see processes says so before any other reason.
            return _verdict(token, entry, checks, "panel_blind" if self._process_dirs_now() is None else code)

        # 1. registered, a real directory, its .git pointing back to its own admin folder.
        registered_path = _worktree_path_of_admin(entry.admin) if os.path.isdir(entry.admin) else None
        if registered_path is None:
            checks["registered"] = False
            return early("gone")
        if _real(registered_path) != _real(entry.path):
            checks["registered"] = False
            return early("changed")
        try:
            folder_st = self._lstat(entry.path)
        except OSError:
            checks["registered"] = False
            return early("gone")
        pointer = _gitdir_of_dotgit_file(entry.path)
        is_main = _main_checkout(entry.common) is not None and _fold(entry.path) == _fold(_main_checkout(entry.common) or "")
        checks["registered"] = (
            stat_mod.S_ISDIR(folder_st.st_mode)
            and pointer is not None
            and _real(pointer) == _real(entry.admin)
            and not is_main
        )
        if not checks["registered"]:
            return early("not_a_worktree")

        # 2. made by Claude Code: directly under <repo>/.claude/worktrees/.
        checks["maker"] = self._maker(entry) == "claude_code"
        # 3. not locked, not leased. The registry is read again now: a lease taken since the
        # last discovery keeps the folder, and a registry that cannot be read leaves the lease
        # half unknown, never "not leased".
        mine = _fold(entry.path)
        locked = os.path.lexists(os.path.join(entry.admin, "locked"))
        registry = self._registry_now()
        # Listed is enough: a folder the app tracks at all (in use, archived, or waiting in its pool
        # for a new session) is the app's to manage, with or without a lease on it at this moment.
        # The pool sits under the same .claude/worktrees as Claude Code's own, so rule 2 (the
        # place) cannot tell them apart, and a pooled folder is clean, merged and idle: exactly
        # what the other rules would let go.
        kept = mine in self._app_leased or mine in self._app_listed or (
            registry is not None and mine in {_fold(p) for p in (*registry[0], *registry[1])})
        if locked or kept:
            checks["unlocked"] = False
        else:
            checks["unlocked"] = None if registry is None else True
        # 4. status exits 0 and prints nothing, and no tracked file hides its edits from it.
        status = self._git(["status", "--porcelain", "--untracked-files=all"], entry.path)
        if status is not None and status[0] == 0:
            if status[1].strip():
                checks["status_clean"] = False
            else:
                hidden = self._hidden_edits(entry)
                checks["status_clean"] = None if hidden is None or hidden else True
        # 5. HEAD is an ancestor of the default branch as last fetched.
        default = self._default_tip(entry.common)
        if default:
            ancestor = self._git(["merge-base", "--is-ancestor", "HEAD", default], entry.path)
            checks["merged"] = None if ancestor is None or ancestor[0] not in (0, 1) else ancestor[0] == 0
        # Whether HEAD is on a branch (SPEC 15.2, lines d and e): read fresh, never from the state
        # reader. Detached, it still counts when a branch or a remote ref holds its commit.
        on_branch = self._on_branch(entry)
        # 6. every ignored entry is regenerable (15.3); the others are counted and three named.
        ignored = self._git(["status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=all"],
                            entry.path)
        ignored_read = ignored is not None and ignored[0] == 0
        local: list[str] = []
        if ignored_read:
            names = [part[3:] for part in ignored[1].split("\0") if part.startswith("!! ")]
            local = [name for name in names if not _is_cache(name)]
            checks["ignored_caches"] = not local
        # 7 and 9: one walk of the whole folder, nothing skipped.
        nested, newest = self._walk_folder(entry, folder_st.st_dev)
        checks["not_nested"] = nested
        now = self._clock()
        admin_newest = self._newest_admin(entry)
        if newest is None or admin_newest is None:
            checks["untouched"] = None
        else:
            checks["untouched"] = now - max(newest, admin_newest) >= RECENT_SECONDS
        # 10. on the same volume as the Trash it would go to.
        try:
            checks["same_volume"] = folder_st.st_dev == self._lstat(self._trash_dir).st_dev
        except OSError:
            checks["same_volume"] = None
        # 8, read LAST: the git calls and the walk above can take tens of seconds, and a
        # session that enters the folder meanwhile must be seen. The process folders, the
        # panel's own-folder control and the sessions' folders are all read here, immediately
        # before the verdict is returned.
        dirs = self._process_dirs_now()
        panel_blind = dirs is None
        if dirs is not None:
            checks["no_process"] = not any(_inside(_fold(d), mine) for d in (*dirs, *self._session_dirs))
        # SPEC 17.6, read here with rule 8 and again at every move (the move judges afresh): an
        # agent of a running session makes a worktree with no lock and works in it with no process
        # of its own inside, so quiet, clean and merged is no proof the session is done with it.
        lease = not panel_blind and self._made_in_live_session(entry)

        tier, kept = _tier_of(checks, on_branch=on_branch, ignored_read=ignored_read, local_count=len(local),
                              locked=locked)
        if lease and tier:
            tier, kept = "", "live_session"  # it could have gone: the lease is why it stays
        refusal = ""
        if panel_blind:
            refusal = "panel_blind"
        elif not tier:
            refusal = kept  # why it is kept, not the first of the ten (rule 2 keeps nothing now)
        else:
            for rule in TRASH_RULES:
                outcome = checks[rule]
                if outcome is True:
                    continue
                refusal = _refusal_for(rule, outcome, locked=locked)
                break
        return _verdict(token, entry, checks, refusal, tier="" if panel_blind else tier, on_branch=on_branch,
                        local_count=len(local), local_names=_local_names(local))

    def _on_branch(self, entry: _Entry) -> bool | None:
        """``True`` when HEAD is on a branch (``git symbolic-ref -q HEAD`` exits 0), or is
        detached at a commit that a branch or a remote ref holds; ``False`` when detached and
        none does, so only this folder's registration keeps its commits; ``None`` when either
        read failed. Tags do not count (SPEC 15.2 names branches and remote refs)."""
        head = self._git(["symbolic-ref", "-q", "HEAD"], entry.path)
        if head is None or head[0] not in (0, 1):
            return None
        if head[0] == 0:
            return True
        refs = self._git(["for-each-ref", "--contains", "HEAD", "--count=1", "--format=%(refname)",
                          "refs/heads", "refs/remotes"], entry.path)
        if refs is None or refs[0] != 0:
            return None
        return bool(refs[1].strip())

    def _hidden_edits(self, entry: _Entry) -> bool | None:
        """Whether a tracked file is flagged assume-unchanged or skip-worktree. Git status
        never reports edits to such a file, so with one present a clean status proves nothing.
        ``git ls-files -v`` tags the first with a lower-case letter and the second with ``S``.
        ``None`` when the list could not be read in full (an exit other than 0, a time-out)."""
        done = self._git(["ls-files", "-v", "-z"], entry.path)
        if done is None or done[0] != 0:
            return None
        for part in done[1].split("\0"):
            if not part:
                continue
            tag = part[0]
            if tag == "S" or tag.islower():
                return True
        return False

    def _made_in_live_session(self, entry: _Entry) -> bool:
        """SPEC 17.6: whether *entry* was made after a live Claude Code session of the same
        repository (its main checkout or any of its worktrees) started, less than
        :data:`LEASE_SECONDS` ago.

        The worktree's creation time is the birth time of its own admin folder under the
        repository's git folder (``<common>/worktrees/<id>``), which ``git worktree add`` makes
        and nothing later replaces. Sessions come from two sources, and either one keeps the
        folder (one source can miss a session the other sees: a session sits in the main
        checkout with no process inside the worktree, and its process can be unreadable):

        * the session registry, handed in by the caller (:meth:`set_session_dirs`): a session
          whose folder lies in the repository, with the registry's start (unknown when it has
          none, or when only a bare folder was handed in);
        * the process table, read now: a Claude Code process whose folder lies in the
          repository, with the process's own start from the kernel.

        A time that cannot be read keeps the folder: a creation time unread while such a session
        lives, or a session whose start is unread. A session whose repository cannot be known
        keeps every folder: a process that cannot be read (a Claude Code process whose folder is
        unreadable among them), and a process walk that fails, or sees no Claude Code process at
        all while the registry lists a live session (then the walk is what is wrong).

        SPEC 17.11: a session whose own folder holds the repository's git folder (a folder above
        the main checkout, the home folder among them) or the worktree itself counts as a
        session of that repository in both sources. Such a session is in no repository, or in
        another one, yet it makes worktrees here with ``git -C`` and its agents work in them
        with no process inside."""
        scan = self._live_sessions()
        mine = _fold(entry.common)
        held = (mine, _fold(entry.path))

        def holds(folded: str) -> bool:
            return any(_inside(place, folded) for place in held)

        memo: dict[str, str | None] = {}
        starts: list[float | None] = []
        for folder, start in self._sessions:
            common = self._walk_up(folder, memo)
            if (common is not None and _fold(common) == mine) or holds(_fold(folder)):
                starts.append(start)
        if scan is None:
            starts.append(None)  # a walk that failed: a session of unknown repository and start
        else:
            by_repo, unreadable, seen, folders = scan
            starts.extend(by_repo.get(mine, ()))
            starts.extend(start for folded, start in folders if holds(folded))
            # One unreadable process is a session of unknown start for every folder: it could be
            # any repository's. So is a walk that saw no session while the registry lists one.
            starts.extend([None] * unreadable)
            if seen == 0 and self._sessions:
                starts.append(None)
        if not starts:
            return False
        created = self._created_at(entry)
        if created is None:
            return True
        if self._clock() - created >= LEASE_SECONDS:
            return False
        return any(start is None or start <= created for start in starts)

    def _live_sessions(self) -> _SessionScan | None:
        """:meth:`_scan_live_sessions`, shared among one slice's verdicts on the slice's own
        thread while it is less than :data:`SESSION_SCAN_SECONDS` old by the monotonic clock;
        a fresh walk everywhere else (a judge outside a slice, another thread)."""
        share = self._session_share
        if share is None or share[0] != threading.get_ident():
            return self._scan_live_sessions()
        held = share[1]
        now = self._monotonic()
        if held and 0.0 <= now - held[0][0] < SESSION_SCAN_SECONDS:
            return held[0][1]
        scan = self._scan_live_sessions()
        held[:] = [(now, scan)]
        return scan

    def _scan_live_sessions(self) -> _SessionScan | None:
        """One walk of the process table: for each repository (its common git folder, folded)
        the starts of the live Claude Code sessions whose folder lies in it (``None`` for a
        start that cannot be read), how many processes could not be read (a Claude Code process
        whose folder cannot be read is one: its repository is unknown), and how many Claude Code
        processes were seen, and every such session's own folder (folded) with its start, whether
        that folder lies in a repository or not (SPEC 17.11). ``None`` when there is no table,
        it cannot be listed, or the list lacks the panel's own process."""
        table = self._table
        if table is None:
            return None
        try:
            pids = tuple(table.pids())
        except Exception:  # noqa: BLE001 - a table that fails is a panel that cannot see (rule 8)
            return None
        if self._own_pid not in pids:
            return None  # a list that came back short or empty is a walk that failed (as rule 8 reads it)
        from .capacity import is_claude_code

        by_repo: dict[str, list[float | None]] = {}
        folders: list[tuple[str, float | None]] = []
        unreadable = 0
        seen = 0
        memo: dict[str, str | None] = {}
        for pid in pids:
            try:
                path = table.path(pid) or ""
                if not is_claude_code(table.argv(pid), path):
                    continue
                seen += 1
                folder = table.cwd(pid)
                if not folder:
                    unreadable += 1  # a session whose folder is unread: any repository's
                    continue
                common = self._walk_up(folder, memo)
                repo = None if common is None else _fold(common)  # a match keeps: folded
                folded = _fold(folder)
            except Exception:  # noqa: BLE001 - one unreadable process: its start is unknown
                unreadable += 1
                continue
            try:
                info = table.info(pid)
            except Exception:  # noqa: BLE001 - a session whose start is unread
                info = None
            start_us = getattr(info, "start_us", None)
            start = start_us / 1e6 if type(start_us) is int and start_us > 0 else None
            folders.append((folded, start))
            if repo is not None:
                by_repo.setdefault(repo, []).append(start)
        return {repo: tuple(starts) for repo, starts in by_repo.items()}, unreadable, seen, tuple(folders)

    def _created_at(self, entry: _Entry) -> float | None:
        """When ``git worktree add`` made *entry*: its admin folder's birth time, or ``None``."""
        try:
            born = getattr(self._lstat(entry.admin), "st_birthtime", None)
        except OSError:
            return None
        return float(born) if isinstance(born, (int, float)) and not isinstance(born, bool) and born > 0 else None

    def _process_dirs_now(self) -> list[str] | None:
        """Every readable process folder, read now; ``None`` when the panel cannot see: it
        cannot read its own folder, or its own pid is missing from the list of pids (a list
        that failed or came back short). Then a folder nobody is found in is a guess, not
        evidence."""
        table = self._table
        if table is None:
            return None
        try:
            if not table.cwd(self._own_pid):
                return None
            pids = tuple(table.pids())
            if self._own_pid not in pids:
                return None
            dirs: list[str] = []
            for pid in pids:
                folder = table.cwd(pid)
                if folder:
                    dirs.append(folder)
            return dirs
        except Exception:  # noqa: BLE001 - a table that fails is a panel that cannot see
            return None

    def _walk_folder(self, entry: _Entry, dev: int) -> tuple[bool | None, float | None]:
        """``(nothing nested, newest mtime)`` over the whole folder; ``(None, None)`` past the
        budget. Nested is a second ``.git`` anywhere below, a folder on another device (a
        mount point), or another registered worktree's folder at or under this one."""
        top = _fold(entry.path)
        nested = True
        # Sorted, every folder at or under *top* starts with it and sits from its place onwards.
        for folded, other in self._folded[bisect.bisect_left(self._folded, (top, "")):]:
            if not folded.startswith(top):
                break
            if other != entry.token and _inside(folded, top):
                nested = False
                break
        newest = 0.0
        seen = 0
        stack = [entry.path]
        while stack:
            folder = stack.pop()
            try:
                items = list(os.scandir(folder))
            except OSError:
                return None, None
            for item in items:
                seen += 1
                if seen > self._walk_budget:
                    return None, None
                try:
                    st = self._lstat(item.path)
                except OSError:
                    return None, None
                newest = max(newest, st.st_mtime)
                if item.name == ".git" and folder != entry.path:
                    nested = False
                if stat_mod.S_ISDIR(st.st_mode):
                    if st.st_dev != dev:
                        nested = False
                        continue
                    stack.append(item.path)
        try:
            newest = max(newest, self._lstat(entry.path).st_mtime)
        except OSError:
            return None, None
        return nested, newest

    def _newest_admin(self, entry: _Entry) -> float | None:
        newest = 0.0
        stack = [entry.admin]
        while stack:
            folder = stack.pop()
            try:
                items = list(os.scandir(folder))
            except OSError:
                return None
            for item in items:
                try:
                    if item.is_dir(follow_symlinks=False):
                        if not (folder == entry.admin and item.name == "logs"):
                            stack.append(item.path)
                        continue
                    newest = max(newest, item.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    return None
        return newest

    # -- for the worker and worktrees_trash only -----------------------------

    def path_of(self, token: str) -> str | None:
        """The folder of a known worktree. For the worker that moves it; never shown or logged."""
        entry = self._entries.get(str(token or ""))
        return entry.path if entry is not None else None

    def created_of(self, token: str) -> float | None:
        """When the worktree now registered under *token* was made (:attr:`Worktree.created`,
        read now), or ``None`` for an unknown token or a time that cannot be read. The move
        compares it with the stamp of the row that was drawn."""
        entry = self._entries.get(str(token or ""))
        return self._created_at(entry) if entry is not None else None

    def reveal_path_of(self, token: str) -> str | None:
        """The folder to show in Finder: only while it is where git has it. One this panel moved
        to the Trash, or whose folder is gone, has nothing to show at its old place."""
        token = str(token or "")
        path = self.path_of(token)
        if not path or token in self._trashed or not os.path.isdir(path):
            return None
        return path

    def names_of(self, token: str) -> tuple[str, str]:
        """``(repo, name)`` for a log line or a sheet; empty strings for an unknown token."""
        entry = self._entries.get(str(token or ""))
        if entry is None:
            rec = self._trashed.get(str(token or ""))
            entry = rec.entry if rec is not None else None
        return (entry.repo, entry.name) if entry is not None else ("", "")

    def note_trashed(self, token: str, landed: str) -> None:
        """Remember, in memory only, where the Trash put a folder (SPEC 14.5: no receipt file)."""
        entry = self._entries.get(token)
        if entry is not None:
            try:
                st = self._lstat(str(landed))
                ident: tuple[int, int] | None = (st.st_dev, st.st_ino)
            except OSError:
                ident = None  # Put back will refuse: it cannot tell this item from another
            self._trashed[token] = _Trashed(token, str(landed), self._clock(), entry, ident)
            self._forget_reading(token)

    def _forget_reading(self, token: str) -> None:
        self._cache.pop(token, None)
        self._offers.pop(token, None)
        self._sizes.pop(token, None)
        self._size_done.pop(token, None)

    def trashed_place(self, token: str) -> tuple[str, str, str] | None:
        """``(where it landed, its old place, its admin folder)`` for Put back, or ``None``."""
        rec = self._trashed.get(str(token or ""))
        if rec is None:
            return None
        return rec.landed, rec.entry.path, rec.entry.admin

    def put_back_check(self, token: str) -> str:
        """``''`` when a Put back may go ahead now, else one of
        ``worktrees_trash.PUT_BACK_REFUSALS``: ``not_in_trash`` (this panel did not move it, or
        forgot), ``trash_item_gone`` (nothing at the place it landed, or another item than the
        one that landed there), ``registration_gone`` (git's record, read by the same reader as
        discovery and the judge, no longer names its old place), ``place_taken``. Never raises."""
        rec = self._trashed.get(str(token or ""))
        if rec is None:
            return "not_in_trash"
        try:
            return _put_back_refusal(rec.landed, rec.entry.path, rec.entry.admin, rec.ident, self._lstat)
        except Exception:  # noqa: BLE001 - a check that cannot be made is a refusal
            return "trash_item_gone"

    def note_put_back(self, token: str) -> None:
        self._trashed.pop(str(token or ""), None)

    def export_trashed(self) -> tuple[Any, ...]:
        """What this engine put in the Trash, as opaque records for :meth:`import_trashed` on an
        engine built later in this process (the settings changed, the job restarted), so Put
        back keeps working while the panel runs (SPEC 14.5). The records hold paths: never
        publish, log or save them."""
        return tuple(sorted(self._trashed.values(), key=lambda rec: rec.moved_at))

    def import_trashed(self, records: Any) -> None:
        """Adopt records an earlier engine of this process exported. A record that is not one,
        or whose fields do not hold together, is dropped; one for a token this engine already
        remembers keeps this engine's own. Never raises."""
        try:
            items = list(records or ())
        except Exception:  # noqa: BLE001 - not a collection of records: nothing to adopt
            return
        for rec in items:
            try:
                if not _valid_trashed(rec) or rec.token in self._trashed:
                    continue
                self._trashed[rec.token] = rec
                self._forget_reading(rec.token)
            except Exception:  # noqa: BLE001 - see the docstring
                continue


def _refusal_for(rule: str, outcome: bool | None, *, locked: bool) -> str:
    """The code for the first rule that did not hold. A rule that could not be read is
    ``status_unreadable`` (``panel_blind`` for the process rule): not offered, and honest that
    nothing was found wrong."""
    if outcome is None:
        return "panel_blind" if rule == "no_process" else "status_unreadable"
    if rule == "maker":
        return "maker"
    if rule == "unlocked":
        return "locked" if locked else "leased"
    if rule == "status_clean":
        return "changes"
    if rule == "merged":
        return "not_merged"
    if rule == "ignored_caches":
        return "ignored_files"
    if rule == "not_nested":
        return "nested"
    if rule == "no_process":
        return "in_use"
    if rule == "untouched":
        return "recent"
    if rule == "same_volume":
        return "other_volume"
    return "not_a_worktree"


def _verdict(token: str, entry: _Entry | None, checks: Mapping[str, bool | None], refusal: str, *,
             tier: str = "", on_branch: bool | None = None, local_count: int = 0,
             local_names: tuple[str, ...] = ()) -> WorktreeVerdict:
    """The verdict. An offered one is always ``safe``: all ten rules hold means made by Claude
    Code, clean, on a branch (main holds it) and only caches among its ignored files."""
    ordered = tuple((rule, checks.get(rule)) for rule in TRASH_RULES)
    offered = not refusal and all(outcome is True for _, outcome in ordered)
    return WorktreeVerdict(
        token=token,
        repo=entry.repo if entry is not None else "",
        name=entry.name if entry is not None else "",
        offered=offered,
        refusal="" if offered else (refusal or "status_unreadable"),
        checks=ordered,
        tier=tier if tier in WORKTREE_TIERS else "",
        on_branch=on_branch,
        local_count=int(local_count),
        local_names=tuple(local_names),
    )


_STATE_REASONS = {"in_use": "in_use", "leased": "leased", "locked": "locked", "recent": "recent",
                  "gone": "gone", "unknown": "status_unreadable"}
"""The reason a row that is never judged (its state keeps it, SPEC 14.3) may not go, as a code of
:data:`TRASH_REFUSALS`, so a surface words every reason with one table."""


def _counts_why(items: Iterable[Worktree]) -> tuple[tuple[str, int], ...]:
    """:attr:`WorktreeSnapshot.counts_why`: for every row that may not go, its reason (the
    verdict's refusal, or for a row its state keeps, that state's code), counted; the commonest
    first, ties by code. An offered row is not counted, nor one whose verdict is not in yet (it
    has no reason, only a wait)."""
    counts: dict[str, int] = {}
    for item in items:
        if item.offered:
            continue
        code = item.refusal or _STATE_REASONS.get(item.state, "")
        if code:
            counts[code] = counts.get(code, 0) + 1
    return tuple(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))


def _replace(item: Worktree, **changes: Any) -> Worktree:
    return replace(item, **changes)


def _verdict_stands(offer: _Offer, key: tuple[Any, ...]) -> bool:
    """Whether a verdict in hand still stands for a row whose key and state are now *key*
    (``(WorktreeEngine._key(...) or (), state)``).

    An offered verdict needs the whole key: rule 5 reads the default branch's tip, the key's
    last part. One that offers nothing leaves the tip out, as ``_size_key`` does: its tier never
    reads the tip (``_tier_of``), so a commit or a fetch that moves main must not judge every such
    row of that repository again (a judge walks the whole folder, about 5.6 s a row on this Mac).
    A branch the new tip now holds still gets judged at once: its state moves from ``unmerged``
    to ``merged``, and the state is part of *key*."""
    if offer.verdict.offered:
        return offer.key == key
    (old, old_state), (new, new_state) = offer.key, key
    return old_state == new_state and tuple(old)[:4] == tuple(new)[:4]


def _with_verdict(item: Worktree, verdict: WorktreeVerdict) -> Worktree:
    """A row with what its verdict says: the offer, the refusal and the tier (SPEC 15.2)."""
    return replace(item, offered=verdict.offered, refusal=verdict.refusal, tier=verdict.tier,
                   on_branch=verdict.on_branch, local_count=verdict.local_count,
                   local_names=verdict.local_names)


_SIZE_KEY_RE = re.compile(r"[0-9a-f]{16}")
"""The shape :meth:`WorktreeEngine._size_key` gives."""
