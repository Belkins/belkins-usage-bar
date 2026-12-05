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
  ``merge-base --is-ancestor`` and ``for-each-ref`` only, with none of the caller's ``GIT_``
  variables (:func:`_git_env`).

Standard library only: this module imports with ``rumps`` and ``claude_swap`` masked.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import json
import os
import stat as stat_mod
import struct
import subprocess
import time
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
                  "changes", "not_merged", "ignored_files", "nested", "in_use", "recent", "other_volume",
                  "panel_blind")
"""Why a folder is not offered. ``status_unreadable`` covers every read that could not be made
in full (status, ancestry, the ignored list, a walk of the folder past its budget): a failed
read means not offered (SPEC 14.4)."""

RECENT_SECONDS = 7200.0
"""Rule 9 and the ``recent`` state: anything changed in the last 120 minutes (``wt-gc.sh``)."""

TRASH_RULES = ("registered", "maker", "unlocked", "status_clean", "merged", "ignored_caches", "not_nested",
               "no_process", "untouched", "same_volume")
"""The ten rules of SPEC 14.4 in order: the codes of :attr:`WorktreeVerdict.checks`."""

CACHE_NAMES = ("node_modules", ".next", ".turbo", "coverage", "playwright-report", "test-results",
               ".pnpm-store", ".DS_Store", "next-env.d.ts", "__pycache__")
"""Rule 6's regenerable caches, by an ignored entry's own name (``wt-gc.sh`` lines 55 and 78)."""
CACHE_SUFFIXES = (".tsbuildinfo",)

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
SIZE_FILES_PER_PASS = 5_000
"""Entries one pass of a size walk lstats in a :meth:`WorktreeEngine.read_slice`, folders and
links counted with files (SPEC 14.7: capped per pass); the pass also stops at the slice's end."""
OFFER_RECHECK_SECONDS = 600.0
"""How long a slice trusts an offer before judging again; the move always judges again."""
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
    """At least this many bytes would be released once the Trash is emptied; offered rows only."""
    size_partial: bool = False
    offered: bool = False
    refusal: str = ""


@dataclass(frozen=True)
class TrashedWorktree:
    token: str
    repo: str
    name: str
    moved_at: float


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
    checks: tuple[tuple[str, bool | None], ...] = ()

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
    default. Folding makes more paths look alike, so it is used only where a match refuses
    (the main checkout, a leased folder, a process or another worktree inside). Where a match
    grants, as the maker test does for rule 2, paths are compared without folding: on a
    case-sensitive volume ``.Claude/Worktrees`` is another folder than Claude Code's."""
    return _real(path).rstrip("/").casefold() or "/"


def _same_place(a: str, b: str) -> bool:
    """Real paths equal as spelled, with no case folding: for a test where a match grants."""
    return (_real(a).rstrip("/") or "/") == (_real(b).rstrip("/") or "/")


def _inside(child: str, parent: str) -> bool:
    """At or under, on a path boundary: ``/x/wt1`` is not inside ``/x/wt10``. Both folded."""
    return child == parent or child.startswith(parent.rstrip("/") + "/")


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
    base = os.path.basename(entry.rstrip("/"))
    return base in CACHE_NAMES or base.endswith(CACHE_SUFFIXES)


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
                pass
            continue
        path = walk.entries.pop()
        seen += 1
        try:
            st = lstat(path)
        except OSError:
            continue
        if st.st_dev != walk.dev:
            continue
        if stat_mod.S_ISDIR(st.st_mode):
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
    key: tuple[Any, ...]
    verdict: WorktreeVerdict
    at: float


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
        self._trashed: dict[str, _Trashed] = {}
        self._session_dirs: tuple[str, ...] = ()
        self._process_dirs: tuple[str, ...] = ()
        self._in_use: dict[str, str] = {}
        self._app_listed: frozenset[str] = frozenset()
        self._app_leased: frozenset[str] = frozenset()
        self._sources: tuple[str, ...] = ()
        self._notes: tuple[str, ...] = ()
        self._root_commons: tuple[str, ...] = ()
        self._root_walked_at: float | None = None
        self._queue: list[str] = []
        self._strikes: set[str] = set()
        self._discovered = False

    # -- discovery ---------------------------------------------------------

    def discover(
        self,
        session_dirs: Iterable[str | None],
        process_dirs: Iterable[str | None],
        *,
        app_listed: Iterable[str] = (),
        app_leased: Iterable[str] = (),
    ) -> None:
        """Find every repository the sources lead to and enumerate its worktrees from git's
        files. *session_dirs* are live sessions' folders, *process_dirs* every process's
        folder; *app_listed* and *app_leased* are worktree folders a caller knows the desktop
        app lists and keeps, added to what the engine's own registry reader returns now. State
        that belongs to a worktree no longer registered is dropped here, so the engine's memory
        follows what exists."""
        sessions = tuple(d for d in session_dirs if isinstance(d, str) and d)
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
        self._commons = {c: c for c in commons}
        self._defaults = {c: self._default_tip(c) for c in commons}
        live = set(entries)
        for store in (self._cache, self._offers, self._sizes):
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
        self._sources = tuple(sources)
        self._notes = tuple(notes)
        self._queue = sorted(entries)
        self._discovered = True

    def set_session_dirs(self, dirs: Iterable[str | None]) -> None:
        """Replace the live sessions' folders that rule 8 reads at the judge. Discovery runs
        every 10 minutes, the worker learns the sessions on every pass: without this a session
        that opened in a folder since the last discovery would not keep it at the click."""
        self._session_dirs = tuple(d for d in dirs if isinstance(d, str) and d)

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
        base = dict(token=entry.token, repo=entry.repo, name=entry.name, maker=maker)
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
        items: list[Worktree] = []
        unread = 0
        unjudged = 0
        forced = False
        for token in sorted(self._entries):
            entry = self._entries[token]
            if token in self._trashed:
                continue
            item = self._state_of(entry, self._cache.get(token), now)
            if item.evidence == EVIDENCE_NOT_READ:
                unread += 1
            if item.state == "merged" and item.maker == "claude_code":
                # A verdict in hand costs no git call and is applied whatever is left of this
                # slice, so an offered row does not vanish for one snapshot. A row with none is
                # judged while the slice has time left, and one per slice even when it has none,
                # so the judging always ends. Until it has, the read is not complete: "0 may go"
                # would be a count nobody took.
                timely = self._monotonic() < deadline or self._offer_current(entry)
                if timely or not forced:
                    forced = forced or not timely
                    item = self._with_offer(entry, item, deadline)
                else:
                    unjudged += 1
            items.append(item)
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
            repos_holding=len(holding),
        )

    def _offer_current(self, entry: _Entry) -> bool:
        """Whether a verdict for this row is in hand and still good: the same key, taken less
        than :data:`OFFER_RECHECK_SECONDS` ago. Applying it costs no git call."""
        offer = self._offers.get(entry.token)
        return (
            offer is not None
            and offer.key == (self._key(entry) or ())
            and self._clock() - offer.at < OFFER_RECHECK_SECONDS
        )

    def _with_offer(self, entry: _Entry, item: Worktree, deadline: float) -> Worktree:
        """A merged, Claude Code-made row is judged in full; the verdict is kept until its key
        moves or :data:`OFFER_RECHECK_SECONDS` pass. Sizes are walked for offered rows only."""
        key = self._key(entry) or ()
        now = self._clock()
        offer = self._offers.get(entry.token)
        if offer is None or offer.key != key or now - offer.at >= OFFER_RECHECK_SECONDS:
            verdict = self.judge(entry.token)
            offer = _Offer(key, verdict, now)
            self._offers[entry.token] = offer
        verdict = offer.verdict
        if not verdict.offered:
            self._sizes.pop(entry.token, None)
            return _replace(item, offered=False, refusal=verdict.refusal)
        walk = self._sizes.get(entry.token)
        if walk is None:
            try:
                dev = self._lstat(entry.path).st_dev
            except OSError:
                return _replace(item, offered=True)
            walk = _SizeWalk([entry.path], dev)
            self._sizes[entry.token] = walk
        if not walk.done and self._monotonic() < deadline:
            _size_step(walk, self._size_budget, self._lstat, deadline, self._monotonic)
        size = walk.figure() if _getattrlist() else None
        return _replace(item, offered=True, size_min=size, size_partial=not walk.done)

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
        # 6. every ignored entry is a cache.
        ignored = self._git(["status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=all"],
                            entry.path)
        if ignored is not None and ignored[0] == 0:
            names = [part[3:] for part in ignored[1].split("\0") if part.startswith("!! ")]
            checks["ignored_caches"] = all(_is_cache(name) for name in names)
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

        refusal = ""
        if panel_blind:
            refusal = "panel_blind"
        else:
            for rule in TRASH_RULES:
                outcome = checks[rule]
                if outcome is True:
                    continue
                refusal = _refusal_for(rule, outcome, locked=locked)
                break
        return _verdict(token, entry, checks, refusal)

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
        others = [_fold(e.path) for t, e in self._entries.items() if t != entry.token]
        nested = not any(_inside(other, top) for other in others)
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


def _verdict(token: str, entry: _Entry | None, checks: Mapping[str, bool | None], refusal: str) -> WorktreeVerdict:
    ordered = tuple((rule, checks.get(rule)) for rule in TRASH_RULES)
    offered = not refusal and all(outcome is True for _, outcome in ordered)
    return WorktreeVerdict(
        token=token,
        repo=entry.repo if entry is not None else "",
        name=entry.name if entry is not None else "",
        offered=offered,
        refusal="" if offered else (refusal or "status_unreadable"),
        checks=ordered,
    )


def _replace(item: Worktree, **changes: Any) -> Worktree:
    return replace(item, **changes)
